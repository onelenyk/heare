"""The core: one conversation, and everything attached to it.

It works with messages, never with sound or sockets. It decides whose
turn it is, what interrupts what, that every message gets an answer,
that «стоп» stops everything, who is asked to do a piece of work and
whether they may. It reads and writes nothing itself: inputs bring
messages, outputs deliver replies, a model writes them, a memory keeps
them, executors do the work.

Two lanes. What the person says — on any channel — is taken at once and
ends whatever was being said. What anything else has to say — a result,
a question from an executor, a reminder — waits until nobody is talking.
"""

from __future__ import annotations

import asyncio
from collections import deque
import itertools
import json
import logging
import time
from typing import AsyncIterator, Awaitable, Callable

from heare.core.forms import (
    Delegator, Executor, Gate, Input, Memory, Message, Model, Outcome, Output,
    Permission, Question, Task, Tools,
)
from heare.core.i18n import N_, _
from heare.core.state import State

logger = logging.getLogger("heare.core")

DEFAULT_PROMPT = (
    "You are a voice assistant. Answer briefly, in the person's language, in "
    "plain prose, no markup — one to three sentences, as in a live talk."
)

# Said when a turn dies below the core — the model, an output, anything.
# Silence is indistinguishable from "it did not hear me", so a broken turn
# still ends with words.
FAILURE_LINE = N_("Something went wrong — I could not answer.")

# Sent once, after a reply that promised work and called no verb.
KEEP_THE_PROMISE = (
    "You just told the person you would do that, but you called no tool, "
    "so nothing is happening. Call the tool you meant now. Write no text."
)

# Asked when the loop has spent its budget and must answer with what it has.
FORCE_ANSWER = (
    "You have looked enough for now. Answer the person's last question in "
    "one to three sentences, using only what you already have. Call no tool."
)

# Fed back instead of running the same call a second time.
LOOKED_ALREADY = (
    "You already called this with these arguments; this is that answer. "
    "Use it, look something else up, or answer."
)

# An instruction, not a label: as a bare tag a small model read a result
# as more input and answered «зараз гляну» a second time.
RESULT_PREFIX = (
    "[work result] The work is done. Here is what came of it — retell it to "
    "the person in one or two sentences, in their language. Do not say you will "
    "check anything: it is checked. Do not say which hands did it. Result:"
)

# The word that means "I have nothing to say". The rule for when to say
# it is text beside the core (``persona.JUDGE``), handed in as ``judge``.
SILENCE = "SILENT"
JUDGE = (
    "The next line was said in the room, not to you by name. If you have "
    f"something to the point, answer briefly. If not, write exactly: {SILENCE}."
)

HISTORY_TURNS = 12
CONTEXTS_KEPT = 20
STOP_VERB = "stop_work"
# How many recent turns an executor is shown: «відкрий той файл» names
# nothing without them.
CONTEXT_TURNS = 6
# An unanswered question about a change is said once more after this long,
# and then waits as long as it takes: silence is not a no. Taken as one, it
# refused work the person was busy saying yes to (24 October).
PERMISSION_REMINDER_S = 60.0
# An executor's question waits this long; the agent's own idle guard is 5 min.
QUESTION_TIMEOUT_S = 240.0
# The longest the brain waits for one piece of work. The agent's own guard
# is 30 minutes; this is the catch-all for a body that went away mid-task.
TASK_S = 35 * 60.0
SAY_CHARS = 70

# A turn may look things up and be asked again: five model calls at most
# (the first included) and eight seconds, then one answer with no tools.
LOOK_STEPS = 5
LOOK_S = 8.0
# Room talk is answered in one go: one lookup after the first call, as before.
ROOM_LOOKS = 1
# One observation is capped, and so is everything a turn feeds back.
LOOK_CHARS = 1500
LOOK_TOTAL_CHARS = 6000


class NoWords:
    """The language the core has when it is handed none: nothing is a
    command and nothing is a promise. A real one (``heare.reactive.agent.language.uk``)
    is given by whoever assembles the app; the core holds no words."""

    def is_halt(self, text: str, names: frozenset = frozenset()) -> bool:
        return False

    def consent(self, text: str, names: frozenset = frozenset()) -> bool | None:
        return None

    def decide(self, text: str, *, speech_ms: float) -> str:
        return "interrupt" if text.strip() else "resume"

    def promises_work(self, reply: str) -> bool:
        return False

    claims_done = promises_work

    def tokens(self, text: str) -> list[str]:
        return text.lower().split()


class Plain:
    """The delegator used until a model is given the job: the first
    executor, the request as it was said, the result as it came back."""

    async def assign(
        self, request: str, history: list[dict], executors: list[Executor]
    ) -> tuple[str, str]:
        talk = "\n".join(f"{m['role']}: {m['content']}" for m in history)
        task = f"{request}\n\nThe last lines of the talk:\n{talk}" if talk else request
        return executors[0].id, task

    async def brief(self, task: Task) -> str:
        return task.result


async def _one(text: str) -> AsyncIterator[str]:
    yield text


class _Port:
    def __init__(self, core: Core) -> None:
        self._core = core

    def started(self, channel: str) -> None:
        self._core._started(channel)

    def heard(self, message: Message) -> None:
        self._core.hear(message)

    def nothing(self, channel: str) -> None:
        self._core._nothing(channel)

    def note(self, channel: str, key: str, value: object) -> None:
        if self._core.state.note(channel, key, value):
            self._core.state.emit("around", key=key, value=value, channel=channel)

    def overheard(self, channel: str, text: str) -> None:
        self._core.state.emit("overheard", text=text, channel=channel)
        self._core._nothing(channel)

    def said_over(self, channel: str, text: str, speech_ms: float, long: bool) -> bool:
        return self._core._said_over(text, speech_ms, long)

    def sounded(self) -> None:
        """An output's sound has ended: say so in the phase, and wake what waits for quiet."""
        self._core._refresh()
        self._core._wake.set()


class _Desk:
    def __init__(self, core: Core, task: Task) -> None:
        self._core, self._task = core, task
        self.follows, self.asked, self.verb = task.follows, task.request, task.verb
        self.session = task.session
        self.verdict: tuple[str, str] = ("person", "")  # who allowed the last, why

    def step(self, text: str) -> None:
        self._task.step = text
        self._core.state.emit("task", **self._task.view())

    async def permit(self, what: str, kind: str = "change", detail: str = "") -> bool:
        allowed, *self.verdict = await self._core._ask(self._task, what, kind, detail)
        return allowed

    async def question(self, text: str) -> str:
        return await self._core._question_of(self._task, text)


class Core:
    def __init__(
        self,
        model: Model,
        *,
        memory: Memory | None = None,
        delegator: Delegator | None = None,
        gate: Gate | None = None,
        prompt: Callable[[], Awaitable[str]] | None = None,
        names: frozenset[str] = frozenset(),
        permission_reminder: float = PERMISSION_REMINDER_S,
        judge: str | Callable[[], str] = JUDGE,
        words: object | Callable[[], object] | None = None,
    ) -> None:
        """names: the assistant's own name in every spelling, lower case.
        It is not a word of a command: «Дока, стоп» is «стоп». ``judge`` and
        ``words`` may be callables, asked again at each use (a live language)."""
        self.model = model
        self.memory = memory
        self.delegator = delegator or Plain()
        self.gate = gate
        self.names = names
        self.permission_reminder = permission_reminder
        self._judge = judge
        self._words = words or NoWords()
        self.state = State()
        self.port = _Port(self)
        self.history: list[dict] = []
        # What the model was last sent, whole: the page shows this and not
        # `system()`, because memory and the judge change it per turn.
        # Kept in memory only: it holds the person's words.
        self.last_context: dict | None = None
        self.contexts: deque[dict] = deque(maxlen=CONTEXTS_KEPT)
        self.inputs: dict[str, Input] = {}
        self.outputs: dict[str, Output] = {}
        self.executors: dict[str, Executor] = {}
        self._prompt = prompt
        self._person: asyncio.Queue[Message] = asyncio.Queue()
        self._quiet: asyncio.Queue[Message] = asyncio.Queue()
        self._wake = asyncio.Event()
        self._turn: asyncio.Task | None = None
        self._hearing: set[str] = set()
        # Outputs paused because the person began to speak over them.
        self._hold: list[Output] | None = None
        self._last_channel = ""
        self._origin = ""
        self._ids = itertools.count(1)
        self._jobs: dict[int, asyncio.Task] = {}
        self._work_done: dict[int, asyncio.Event] = {}
        self._inline_waiters: set[int] = set()
        self._permission: Permission | None = None
        self._answered: asyncio.Future | None = None
        self._question: Question | None = None
        self._spoken: asyncio.Future | None = None
        self._asking = asyncio.Lock()
        self._taking = False
        self._tools: Tools | None = None
        self._turn_started: float | None = None
        self._first_word: float | None = None

    # -- attaching parts --------------------------------------------------

    def add_input(self, part: Input) -> None:
        self.inputs[part.name] = part
        self.state.parts["inputs"] = sorted(self.inputs)

    def add_output(self, part: Output) -> None:
        self.outputs[part.name] = part
        self.state.parts["outputs"] = sorted(self.outputs)

    def add_executor(self, part: Executor) -> None:
        self.executors[part.id] = part
        self.state.parts["executors"] = sorted(self.executors)

    def attach_tools(self, tools: Tools) -> None:
        self._tools = tools

    @property
    def words(self) -> object:
        return self._words() if callable(self._words) else self._words

    @property
    def judge(self) -> str:
        return self._judge() if callable(self._judge) else self._judge

    # -- controls ---------------------------------------------------------

    def controls(self) -> dict[str, dict]:
        """Every switch and dial the attached parts have, by part. The
        core does not know what a microphone is; a part that has controls
        says so, and the core only passes them along."""
        found: dict[str, dict] = {}
        for part in (*self.inputs.values(), *self.outputs.values(), *self.executors.values()):
            own = getattr(part, "controls", None)
            if own is not None:
                found[part.name] = dict(own)
        return found

    def control(self, part: str, name: str, value) -> dict:
        """Turn one of them. Raises KeyError for a part or a control that
        does not exist, ValueError for a value it cannot take."""
        for group in (self.inputs, self.outputs, self.executors):
            target = group.get(part)
            if target is not None and hasattr(target, "set_control"):
                if name not in target.controls:
                    raise KeyError(name)
                target.set_control(name, value)
                self.state.emit("control", part=part, name=name, value=target.controls[name])
                return dict(target.controls)
        raise KeyError(part)

    async def halt(self) -> int:
        """Stop the reply and all work, now, without a word: the button's
        «стоп». Returns how many tasks were called off."""
        await self._interrupt()
        self._clear_interrupt()
        called_off = self.stop_all()
        self.state.emit("halted", tasks=called_off)
        self._refresh()
        return called_off

    # -- running ----------------------------------------------------------

    async def run(self) -> None:
        """Listen and answer until cancelled."""
        port = self.port
        tasks = [
            asyncio.create_task(part.run(port), name=f"input-{name}")
            for name, part in self.inputs.items()
        ]
        tasks.append(asyncio.create_task(self._converse(), name="core"))
        try:
            await asyncio.gather(*tasks)
        finally:
            if self._turn is not None:
                tasks.append(self._turn)
            tasks.extend(self._jobs.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def hear(self, message: Message) -> None:
        """Take a message. Anything may call this: an input, the API."""
        self._hearing.discard(message.channel)
        (self._person if message.person else self._quiet).put_nowait(message)
        self._wake.set()

    def hydrate(self, messages: list[dict]) -> None:
        """Start the next process with the last turns, not an empty room."""
        kept = [{"role": m["role"], "content": m["content"]} for m in messages
                if isinstance(m, dict) and m.get("role") in {"user", "assistant"}
                and isinstance(m.get("content"), str) and m["content"]]
        self.history[:] = kept[-HISTORY_TURNS:]

    def _started(self, channel: str) -> None:
        self._hearing.add(channel)
        if self._hold is None:
            pausable = [
                o for o in self.outputs.values()
                if o.speaking and "pause" in o.abilities
            ]
            for output in pausable:
                output.pause()
            self._hold = pausable or None
        self._refresh()

    def _nothing(self, channel: str) -> None:
        self._hearing.discard(channel)
        self._resume()
        self._refresh()
        self._wake.set()

    def _said_over(self, text: str, speech_ms: float, long: bool) -> bool:
        """A voice over a reply, understood. Talking past the hold is an
        interruption unless nothing was said: a cough is loud and can last
        a second, and it must not cost the sentence."""
        if self._hold is None:
            return True
        if long:
            verdict = "interrupt" if text.strip() else "resume"
        else:
            verdict = self.words.decide(text, speech_ms=speech_ms)
        if verdict == "resume":
            self._resume()
            self._refresh()
            return False
        held, self._hold = self._hold, None
        for output in held:
            output.stop()
        if verdict == "cancel" and self.words.is_halt(text, self.names):
            self.stop_all()
        return True

    def _resume(self) -> None:
        hold, self._hold = self._hold, None
        for output in hold or ():
            output.resume()

    def _refresh(self) -> None:
        if any(o.speaking for o in self.outputs.values()) and self._hold is None:
            self.state.set_phase("speaking")
        elif self._turn is not None and not self._turn.done():
            self.state.set_phase("thinking")
        elif self._hearing:
            self.state.set_phase("hearing")
        else:
            self.state.set_phase("idle")

    def _is_quiet(self) -> bool:
        return (
            (self._turn is None or self._turn.done())
            and not self._hearing
            and self._hold is None
            and not any(o.speaking for o in self.outputs.values())
        )

    @property
    def settled(self) -> bool:
        """Nothing queued, nothing being answered, nobody talking."""
        return (
            self._person.empty() and self._quiet.empty()
            and not self._taking and self._is_quiet()
        )

    async def _next(self) -> Message:
        while True:
            if not self._person.empty():
                return self._person.get_nowait()
            if not self._quiet.empty() and self._is_quiet():
                return self._quiet.get_nowait()
            self._wake.clear()
            if not self._person.empty():
                continue
            # Something is waiting for quiet: look again soon. Otherwise
            # sleep until a message arrives.
            patience = None if self._quiet.empty() else 0.05
            try:
                await asyncio.wait_for(self._wake.wait(), patience)
            except TimeoutError:
                pass

    async def _converse(self) -> None:
        while True:
            message = await self._next()
            self._taking = True
            try:
                await self._take(message)
            except Exception:
                logger.exception("turn could not be taken: %.80r", message.text)
            finally:
                self._taking = False

    async def _take(self, message: Message) -> None:
        self._origin = message.origin if message.person else ""
        if not message.person:
            self._turn = asyncio.create_task(self._answer(message))
            return
        held = self._hold is not None
        if not message.addressed and not held:
            # Room talk does not end a turn in progress — and while
            # something is playing, what is not said to the assistant by
            # name is the music or the film, and is left alone.
            why = ("busy" if self._turn is not None and not self._turn.done()
                   else "playing" if self.state.around_any("playing") else "")
            if why:
                self.state.emit("overheard", text=message.text, channel=message.channel, why=why)
                return
        self._last_channel = message.reply_on or message.channel
        if message.addressed:
            # ``person`` says whose words these are: the engine's own remark
            # comes back as heard, and must not count as the person answering.
            self.state.emit("heard", text=message.text, channel=message.channel,
                            person=message.person)

        if self._question is not None and self._spoken is not None:
            if self.words.is_halt(message.text, self.names):
                await self._halt(message)
                return
            self.answer(self._question.id, message.text)
            await self._keep("user", message.text, message.channel)
            self.history.append({"role": "user", "content": message.text})
            return
        if self._permission is not None:
            verdict = self.words.consent(message.text, self.names)
            if verdict is not None:
                self._resume()
                self.permit(self._permission.id, verdict)
                await self._keep("user", message.text, message.channel)
                self.history.append({"role": "user", "content": message.text})
                # A yes met with silence looks like not being heard.
                await self._interrupt()
                self._turn = asyncio.create_task(self._answer(Message(
                    text=_("Okay.") if verdict else _("Okay, I won't."),
                    channel=message.channel, reply_on=message.reply_on, verbatim=True,
                )))
                return
        if self.words.is_halt(message.text, self.names):
            await self._halt(message)
            return
        if held:
            verdict = self.words.decide(message.text, speech_ms=message.speech_ms or 0.0)
            if verdict == "resume":
                self._resume()
                self._refresh()
                return
            if verdict == "cancel":
                await self._halt(message)
                return
        await self._interrupt()
        self._turn = asyncio.create_task(self._answer(message))

    async def _interrupt(self) -> None:
        """End what is being said. The person's turn begins on a clean line."""
        self._hold = None
        for output in self.outputs.values():
            if output.speaking:
                output.stop()
        turn = self._turn
        if turn is not None and not turn.done():
            turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)

    def _clear_interrupt(self) -> None:
        self._pending_interrupt = None
        if self.state.approval is not None:
            self.state.approval = None
            self.state.emit("approval_closed")

    async def _halt(self, message: Message) -> None:
        """«Стоп» as a turn: the reply and the work stop, and it says so.
        Never sent to the model — a command has to work every time."""
        await self._interrupt()
        self._clear_interrupt()
        called_off = self.stop_all()
        await self._keep("user", message.text, message.channel)
        self.history.append({"role": "user", "content": message.text})
        line = _("Stopped.") if called_off else _("Okay.")
        self._turn = asyncio.create_task(self._answer(Message(
            text=line, channel=message.channel, reply_on=message.reply_on,
            verbatim=True,
        )))

    # -- one exchange -----------------------------------------------------

    def _output_for(self, message: Message) -> Output | None:
        """Where the question came from; for news nobody asked for, where
        the person last was."""
        name = (
            message.reply_on or message.channel if message.person
            else self._last_channel
        )
        return self.outputs.get(name) or next(iter(self.outputs.values()), None)

    async def _answer(self, message: Message) -> None:
        out = self._output_for(message)
        try:
            if message.verbatim:
                # Part of the conversation the model reads next turn:
                # without «Зупинив.» in it, it went on describing the
                # work it had just been told to stop.
                self.history.append({"role": "assistant", "content": message.text})
                await self._say(out, message.text)
                said = {"text": message.text, "channel": out.name if out else "",
                        "failed": None, "seconds": 0.0, "first": 0.0,
                        "calls": 0, "looked": 0}
                await self._keep("assistant", message.text, said["channel"], said)
                self.state.emit("said", **said)
                return
            await self._exchange(message, out)
        except Exception:
            # A failure anywhere in the turn still ends with words and an event.
            logger.exception("the turn could not be completed")
            await self._say_failure(out)
            await self._keep("assistant", _(FAILURE_LINE), out.name if out else "",
                             {"failed": "model", "seconds": 0.0, "first": 0.0,
                              "calls": 0, "looked": 0})
        finally:
            self._turn = None if self._turn is asyncio.current_task() else self._turn
            self._refresh()
            self._wake.set()

    async def _exchange(self, message: Message, out: Output | None) -> None:
        # Room talk is answered in one go: the model either replies or
        # says the one word for silence, and that word never reaches an
        # output. (It used to be asked twice — once to decide, once to
        # answer — and every such reply cost a second of waiting.)
        judged = not message.addressed
        system = await self.system()
        if judged:
            system = f"{system}\n\n{self.judge}"
        elif message.person:
            await self._keep("user", message.text, message.channel)
        self.history.append({"role": "user", "content": message.text})
        turns = self.history[-HISTORY_TURNS:]
        messages = [{"role": "system", "content": system}, *turns]
        self.last_context = {"at": time.time(), "messages": [dict(m) for m in messages]}
        self.contexts.append(self.last_context)
        self.state.set_phase("thinking")

        failure: str | None = None
        reply, calls, outcome = "", [], "done"
        spent = 1
        try:
            started = time.monotonic()
            self._turn_started, self._first_word = started, None
            intr = getattr(self, "_pending_interrupt", None)
            if (intr is not None and not judged and message.person
                    and hasattr(self.model, "resume")
                    and self.words.consent(message.text, self.names) is not None):
                self._clear_interrupt()
                reply, calls, outcome, broke = await self._voice(
                    out, messages, judged, resume_answer=message.text,
                    resume_thread=intr.get("thread_id"))
            else:
                if not judged and message.person:
                    self._clear_interrupt()
                reply, calls, outcome, broke = await self._voice(out, messages, judged)
            if judged:
                if not reply and not calls:
                    # It chose silence. Nothing is kept: what was not
                    # said to it is not its to remember.
                    self.history.pop()
                    self.state.emit("overheard", text=message.text,
                                    channel=message.channel, why="chose silence")
                    return
                self.state.emit("heard", text=message.text, channel=message.channel)
                await self._keep("user", message.text, message.channel)
            reply, calls, outcome, broke, spent = await self._look_around(
                out, messages, judged, message.person, reply, calls, outcome,
                broke, started)
            if broke:
                failure, reply = "model", ""
            if (
                not judged and spent > 1 and message.person
                and outcome != "stopped" and failure is None and reply
            ):
                outcome = await self._say(out, reply)
            acted: list[tuple[dict, str]] = []
            for call in (calls if outcome != "stopped" and not broke else []):
                spoken = await self._run_verb(call)
                # The model already said something; «Беру.» on top of
                # «Зараз гляну.» is the same thing said twice. A verb
                # that only acknowledges speaks when the model did not.
                if call.get("name") in self._acknowledging():
                    if reply:
                        continue
                    # «Stop» must be heard even if the model is what hangs,
                    # and a `say` is already the model's own words.
                    args = call.get("arguments")
                    worded = isinstance(args, dict) and args.get("say")
                    if call.get("name") != STOP_VERB and not worded:
                        acted.append((call, spoken))
                        continue
                if spoken:
                    reply = f"{reply} {spoken}".strip()
                    outcome = await self._say(out, spoken)
                    if outcome == "stopped":
                        break
            if acted and not reply and outcome != "stopped":
                # The words are the model's: it knows what language this is.
                self.state.set_phase("thinking")
                reply, _calls, outcome, broke = await self._voice(
                    out, [*messages, *self._tool_turns("", acted)], verbs=[])
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("output failed: reply written but not delivered")
            failure = "output"

        if reply:
            self.history.append({"role": "assistant", "content": reply})
        if failure is not None:
            await self._say_failure(out)
        recorded = reply or (_(FAILURE_LINE) if failure else "")
        seconds = (round(time.monotonic() - self._turn_started, 2)
                   if self._turn_started is not None else 0.0)
        first = (round(self._first_word - self._turn_started, 2)
                 if self._first_word is not None and self._turn_started is not None
                 else 0.0)
        said = {"text": recorded, "channel": out.name if out else "",
                "failed": failure, "seconds": seconds, "first": first,
                "calls": spent, "looked": max(spent - 1, 0)}
        if recorded:
            await self._keep("assistant", recorded, said["channel"], said)
        self.state.emit("said", **said)

        if (
            failure is None and not calls and not getattr(self, "_acted_internally", False)
            and message.person and outcome != "stopped" and self._verbs()
        ):
            if self.words.promises_work(reply) or (
                len(self._acknowledging()) > 2 and self.words.claims_done(reply)
            ):
                await self._keep_the_promise(messages, reply, out)

    async def _look_around(
        self, out: Output | None, messages: list[dict], judged: bool,
        person: bool, reply: str, calls: list[dict], outcome: str, broke: bool,
        started: float,
    ) -> tuple[str, list[dict], str, bool, int]:
        """One turn's look-ups: run them, feed them back, ask again until
        the budget is spent; then one answer with no tools. Returns the
        reply, the calls, how delivery ended, whether the model fell
        over, and how many model calls the turn spent."""
        limit = ROOM_LOOKS + 1 if judged else LOOK_STEPS
        spent = 1
        ran: dict[str, str] = {}
        fed = 0
        repeats = 0
        must_answer = False
        while (
            person
            and not broke
            and outcome != "stopped"
            and calls
            and self._tools is not None
            and spent < limit
            and time.monotonic() - started < LOOK_S
            and all(self._tools.lookup(str(c.get("name", ""))) for c in calls)
        ):
            results: list[tuple[dict, str]] = []
            enough = False
            for call in calls:
                key = json.dumps(
                    [call.get("name"), call.get("arguments")],
                    sort_keys=True, default=str,
                )
                if key in ran:
                    repeats += 1
                    text = f"{LOOKED_ALREADY}\n{ran[key]}"
                else:
                    text = await self._run_verb(call)
                    if len(text) > LOOK_CHARS:
                        text = text[:LOOK_CHARS] + "…"
                    ran[key] = text
                if fed + len(text) > LOOK_TOTAL_CHARS:
                    enough = True
                    break
                fed += len(text)
                results.append((call, text))
                if repeats >= 2:
                    enough = True
                    break
            if results:
                # In place: the caller still holds this list for the
                # promise retry after the look-ups.
                messages += self._tool_turns(reply, results)
            spent += 1
            if enough:
                must_answer = True
                break
            self.state.set_phase("thinking")
            reply, calls, outcome, broke = await self._voice(
                out if judged else None, messages, judged
            )
        if (
            not must_answer and spent > 1 and person and not broke
            and outcome != "stopped" and calls and self._tools is not None
            and all(self._tools.lookup(str(c.get("name", ""))) for c in calls)
            and (spent >= limit or time.monotonic() - started >= LOOK_S)
        ):
            must_answer = True
        if must_answer:
            reply, calls, outcome, broke = await self._voice(
                out if judged else None,
                [*messages, {"role": "user", "content": FORCE_ANSWER}], judged, verbs=[])
            calls = []
        return reply, calls, outcome, broke, spent

    async def _voice(
        self, out: Output | None, messages: list[dict], may_be_silent: bool = False,
        verbs: list[dict] | None = None, *, resume_answer: str | None = None,
        resume_thread: str | None = None,
    ) -> tuple[str, list[dict], str, bool]:
        """The model's reply, delivered while it is written. Returns the
        text, the verbs it called, how delivery ended, and whether the
        model fell over — which is not the output's failure and must not
        be reported as one. With ``may_be_silent`` the first few letters
        are held back until it is clear they are not the word for
        silence; if they are, nothing is delivered and the text is empty.
        ``verbs`` narrows what the model is offered for this call: an
        empty list asks for words alone, when the turn must answer now."""
        parts: list[str] = []
        calls: list[dict] = []
        broke = False
        held, decided = "", not may_be_silent
        schemas = self._schemas() if verbs is None else verbs
        (self.last_context or {})["verbs"] = schemas
        self._acted_internally = False

        async def pieces() -> AsyncIterator[str]:
            nonlocal broke, held, decided
            try:
                stream = (
                    self.model.resume(resume_answer, thread_id=resume_thread)
                    if resume_answer is not None
                    else self.model.reply(messages, schemas)
                )
                async for event in stream:
                    kind = event.get("type")
                    if kind == "acted":
                        self._acted_internally = True
                    elif kind == "thinking":
                        chunk_t = str(event.get("text", ""))
                        if chunk_t:
                            self.state.emit("thinking", text=chunk_t)
                    elif kind == "interrupt":
                        self._pending_interrupt = event
                        payload = event.get("payload") or {}
                        ask = str(payload.get("reason") or "").strip()
                        self.state.approval = {"tool": str(payload.get("tool") or ""), "reason": ask, "thread_id": str(event.get("thread_id") or "")}
                        self.state.emit("approval", **self.state.approval)
                        if ask:
                            if not parts and out is not None:
                                self.state.set_phase("speaking")
                                if self._first_word is None:
                                    self._first_word = time.monotonic()
                            decided = True
                            parts.append(ask)
                            yield ask
                    elif kind == "delta":
                        text = event["text"]
                        if not decided:
                            held += text
                            start = held.strip().upper()
                            if SILENCE.startswith(start) or start.startswith(SILENCE):
                                continue  # silence, or still could be
                            decided, text = True, held
                        if not parts and out is not None:
                            self.state.set_phase("speaking")
                            if self._first_word is None:
                                self._first_word = time.monotonic()
                        parts.append(text)
                        yield text
                    elif kind == "tool_call":
                        calls.append(event)
                    elif kind == "usage":
                        self.state.emit(
                            "usage", **{k: v for k, v in event.items() if k != "type"}
                        )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("model failed mid-reply")
                broke = True
            if not decided and held.strip() and not held.strip().upper().startswith(SILENCE):
                parts.append(held)  # a short answer that only looked like the start
                yield held

        if out is None:
            async for _piece in pieces():
                pass
            outcome = "done"
        else:
            outcome = await out.say(pieces())
        return "".join(parts).strip(), calls, outcome, broke

    def _tool_turns(
        self, reply: str, results: list[tuple[dict, str]]
    ) -> list[dict]:
        """The reply and what its lookup calls found, in the protocol's
        own turns: an assistant turn that called them, then one result."""
        ids = [
            call.get("id") or f"call_{index}"
            for index, (call, _) in enumerate(results, 1)
        ]
        calls = []
        for call_id, (call, _said) in zip(ids, results):
            arguments = call.get("arguments") or {}
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments, ensure_ascii=False)
            calls.append({
                "id": call_id,
                "type": "function",
                "function": {"name": call.get("name", ""), "arguments": arguments},
            })
        turns = [{"role": "assistant", "content": reply, "tool_calls": calls}]
        for call_id, (_call, spoken) in zip(ids, results):
            turns.append({"role": "tool", "tool_call_id": call_id, "content": spoken})
        return turns

    async def _keep_the_promise(
        self, messages: list[dict], reply: str, out: Output | None
    ) -> None:
        """«Гляну, секунду» with no verb called: ask once more for the
        call. That is all — handing the person's words to an executor
        when the call still did not come turned a refusal («скажи, і я
        зроблю») into a job nobody asked for."""
        again = [
            *messages,
            {"role": "assistant", "content": reply},
            {"role": "user", "content": KEEP_THE_PROMISE},
        ]
        calls: list[dict] = []
        try:
            async for event in self.model.reply(again, self._schemas()):
                if event.get("type") == "tool_call":
                    calls.append(event)
        except Exception:
            logger.exception("asking for the promised call failed")
            return
        logger.info("promise without a call: asked again, got %d call(s)", len(calls))
        for call in calls:
            spoken = await self._run_verb(call)
            # The model already said it; an acknowledgement again is noise.
            if spoken and call.get("name") not in self._acknowledging():
                await self._say(out, spoken)

    async def system(self) -> str:  # public: `make prompt` shows it
        prompt = DEFAULT_PROMPT
        if self._prompt is not None:
            try:
                prompt = await self._prompt()
            except Exception:
                logger.exception("prompt could not be built — using the default")
        if self.memory is not None:
            try:
                known = await self.memory.always()
            except Exception:
                logger.exception("memory.always failed (non-fatal)")
                known = ""
            if known:
                prompt = f"{prompt}\n\n{known}"
        for output in self.outputs.values():
            shown = getattr(output, "context", lambda: "")()
            if shown:
                prompt = f"{prompt}\n\n{shown}"
        return f"{prompt}{self._known()}"

    def _known(self) -> str:
        """What it knows without being told: the work and the room. Asked
        «що ти зараз робиш?» after everything was stopped, it answered
        that the work was under way — it had no way to know."""
        # Stated as the system's record, not as the assistant's own past:
        # worded «справи, які ти доручав», the model began to answer
        # «доручив агенту» to every new request and call nothing.
        lines = []
        for task in list(self.state.tasks.values())[-5:]:
            status = {"running": "RUNNING", "done": "done", "failed": "failed",
                      "stopped": "stopped"}.get(task.status, task.status)
            line = f"- {status}: {task.request[:90]}"
            # What it is at and what came of it: without, «що ти знайшов?» had no answer.
            if task.status == "running" and task.step:
                line += f" — now: {task.step[:80]}"
            elif task.result:
                line += f"\n  result: {' '.join(task.result.split())[:400]}"
            lines.append(line)
        busy = sum(t.status == "running" for t in self.state.tasks.values())
        known = ("\n\nThe system's record of work (not your words). Running now: "
                 f"{busy}" + ("" if busy else " — you are doing nothing now")
                 + "." + ("\n" + "\n".join(lines) if lines else "")
                 + "\nWork exists only when it is in this record. A new request for "
                 "work is always a new delegate call; saying it is handed over "
                 "without the call does nothing.") if self.executors else ""
        if self._permission is not None:
            known += ("\n\nA permission question waits for an answer: «"
                      f"{self._permission.what[:120]}». Only the person allows it — by word "
                      "or button; you never allow it, nor say that you did.")
        playing = self.state.around_any("playing")
        if playing:
            known += ("\n\nSound is playing nearby (" + ", ".join(map(str, playing)) + "). "
                      "While it plays, you answer only when called by name.")
        return known

    async def _say(self, out: Output | None, text: str) -> str:
        if out is None or not text:
            return "done"
        self.state.set_phase("speaking")
        return await out.say(_one(text))

    async def _say_failure(self, out: Output | None) -> None:
        try:
            await self._say(out, _(FAILURE_LINE))
        except Exception:
            logger.exception("the failure line could not be delivered either")
        self.state.emit("failed", channel=out.name if out else "")

    async def _keep(self, role: str, text: str, channel: str,
                    fields: dict | None = None) -> None:
        """Memory must never break the conversation."""
        if self.memory is None:
            return
        try:
            await self.memory.keep(role, text, channel, fields)
        except Exception:
            logger.exception("memory.keep failed (non-fatal)")

    # -- verbs ------------------------------------------------------------

    def _verbs(self) -> dict[str, tuple[dict, Callable[[dict], Awaitable[str]]]]:
        """What the model may call. A verb that cannot do anything here is
        not offered: a tool the model can see is a promise."""
        verbs = dict(self._tools.verbs()) if self._tools is not None else {}
        # What an output lets the model write on directly (a canvas).
        for output in self.outputs.values():
            for schema, run in getattr(output, "verbs", lambda: ())():
                verbs[schema["function"]["name"]] = (schema, run)
        return verbs

    def _acknowledging(self) -> set[str]:
        """Verbs whose answer is only «done»: said when nothing else was."""
        names = set(self._tools.acknowledging()) if self._tools is not None else set()
        for output in self.outputs.values():
            for schema, _run in getattr(output, "verbs", lambda: ())():
                names.add(schema["function"]["name"])
        return names

    def _schemas(self) -> list[dict]:
        return [schema for schema, _ in self._verbs().values()]

    async def _run_verb(self, call: dict) -> str:
        """A verb's answer is said as returned, so each returns a finished
        sentence and none raises into the turn."""
        name = call.get("name", "")
        arguments = call.get("arguments") or {}
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments or "{}")
            except ValueError:
                arguments = {}
        found = self._verbs().get(name)
        if found is None:
            self.state.emit("cannot", what=name, why="no such verb")
            return _("I do not know that action.")
        self.state.emit("verb", name=name, arguments=arguments)
        try:
            return await found[1](arguments)
        except Exception:
            logger.exception("verb %s failed: %.200s", name, arguments)
            return _("That did not work. Try again.")

    # -- work -------------------------------------------------------------

    def delegate(self, request: str, follows: bool = False, hand: str = "",
                 verb: str = "", session: str = "") -> Task:
        """Hand a piece of work off. Returns at once; the result arrives
        later as a message of its own, in the quiet lane."""
        task = Task(next(self._ids), request, executor="", follows=follows,
                    origin=self._origin, hand=hand, explicit=bool(hand),
                    verb=verb, session=session)
        # A continuation keeps context, never permission.
        self.state.tasks[task.id] = task
        self._work_done[task.id] = asyncio.Event()
        job = asyncio.create_task(self._work(task), name=f"task-{task.id}")
        self._jobs[task.id] = job
        job.add_done_callback(lambda _: self._jobs.pop(task.id, None))
        return task

    async def _work(self, task: Task) -> None:
        done_ev = self._work_done.get(task.id)
        try:
            if task.verb:
                # An order is not routed and not reworded: it names its hands.
                if task.hand not in self.executors:
                    raise LookupError(f"no hands {task.hand!r}")
                name, text = task.hand, task.request
            else:
                name, text = await self.delegator.assign(
                    task.request, self.history[-CONTEXT_TURNS:],
                    list(self.executors.values()),
                )
            task.executor, task.brief = name, text
            self.state.emit("task", **task.view())
            outcome = await asyncio.wait_for(
                self.executors[name].run(text, _Desk(self, task)), TASK_S)
            task.status, task.result = (
                (outcome.status, outcome.text) if isinstance(outcome, Outcome)
                else ("done", outcome))
        except asyncio.CancelledError:
            task.status = "stopped"
            task.ended = time.time()
            if done_ev is not None:
                done_ev.set()
            self._work_done.pop(task.id, None)
            self.state.emit("task", **task.view())
            raise
        except TimeoutError:
            logger.warning("task %d: the hands did not answer in %d s",
                           task.id, int(TASK_S))
            task.status, task.result = "failed", _("The hands did not answer in time.")
        except Exception as exc:  # failed work must still be reported
            logger.exception("task %d failed: %.120s", task.id, task.request)
            task.status, task.result = "failed", f"Failed: {exc}"
        task.ended = time.time()
        if done_ev is not None:
            done_ev.set()
        self._work_done.pop(task.id, None)
        if task.id in self._inline_waiters:
            await asyncio.sleep(0)
        if task.status == "stopped" or getattr(task, "_inline_consumed", False):
            news = "" if getattr(task, "_inline_consumed", False) else task.result
        else:
            try:
                news = await self.delegator.brief(task)
            except Exception:
                logger.exception("briefing failed — saying the result as it came")
                news = task.result
        # Named only when others are still running: one result needs no
        # label, two arriving out of order cannot be told apart without.
        others = any(t.status == "running" for t in self.state.tasks.values())
        tag = f" [{task.request[:40]}]" if (others and news) else ""
        # The engine delivers it: the core says only that a piece of work
        # ended and what came of it, and never puts it into the conversation
        # itself. Delivery is the engine's job now — see docs/engine.md, D3.
        self.state.emit("task", **task.view(), news=f"{tag} {news}".strip())

    async def wait_task(self, task_id: int, timeout: float = 1.8) -> Task | None:
        """Wait briefly for a fast hand task; if it finishes in time, mark it inline."""
        task = self.state.tasks.get(task_id)
        if task is None:
            return None
        done_ev = self._work_done.get(task_id)
        if done_ev is not None and not done_ev.is_set():
            self._inline_waiters.add(task_id)
            try:
                await asyncio.wait_for(done_ev.wait(), timeout=timeout)
            except TimeoutError:
                return None
            finally:
                self._inline_waiters.discard(task_id)
        if task.status in ("done", "failed"):
            task._inline_consumed = True  # type: ignore[attr-defined]  # internal mark for _work
            return task
        return None

    def stop_task(self, task_id: int) -> bool:
        job = self._jobs.get(task_id)
        if job is None or job.done():
            return False
        job.cancel()
        # A question still waiting for this work is answered for it: no.
        # Hands across the door wait on it outside the job, and a question
        # that never times out would hold them for good.
        if self._permission is not None and self._permission.task == task_id:
            self.permit(self._permission.id, False)
        return True

    def stop_all(self) -> int:
        """Call off everything in flight. «Стоп» has to mean stop."""
        return sum(self.stop_task(task_id) for task_id in list(self._jobs))

    def report_skill_task(self, pid: str, job_id: int | None, request: str, status: str,
                          result: str = "", step: str = "") -> int:
        task = self.state.tasks.get(job_id) if job_id is not None else None
        if task is None:
            task = Task(next(self._ids), request, pid, status="running", started=time.time())
            self.state.tasks[task.id] = task
        if status == "running":
            task.step = step
            self.state.emit("task", **task.view())
        else:
            task.status, task.result, task.ended = status, result, time.time()
            self.state.emit("task", **task.view(), news=result)
        return task.id

    async def ask_skill_permission(self, pid: str, job_id: int, what: str, kind: str = "change",
                                   detail: str = "") -> tuple[bool, str, str]:
        return await self._ask(self.state.tasks.get(job_id) or Task(job_id or next(self._ids), what, pid), what, kind, detail)

    async def ask_skill_question(self, pid: str, job_id: int, question: str) -> str:
        return await self._question_of(self.state.tasks.get(job_id) or Task(job_id or next(self._ids), question, pid), question)

    # -- permission -------------------------------------------------------

    async def _ask(self, task: Task, what: str, kind: str,
                   detail: str = "") -> tuple[bool, str, str]:
        """Reading is free; a change waits for the person's yes, unless the
        gate finds it plainly what they asked for. The yes is caught by code
        from the person's own lane, never read out of a model's reply.
        Returns (allowed, by whom, why)."""
        if kind == "read":
            return True, "person", ""
        why = ""
        if kind == "judge" and self.gate is not None:
            try:  # a gate that fails has said: ask
                allowed, why = await self.gate.decide(
                    task, self.history[-CONTEXT_TURNS:], what, detail)
            except Exception:
                logger.exception("the gate failed on %.80s — asking", what)
                allowed, why = False, _("the judge did not answer")
            self.state.emit("judged", task=task.id, what=what, allowed=allowed, why=why)
            if allowed:
                return True, "judge", why
        async with self._asking:
            # A yes is kept for the exact action it was said about; a
            # different change is a new question. A no holds for the task.
            if kind != "judge":
                if task.allowed is False:
                    return False, "person", ""
                if (what, detail) in task.approved:
                    return True, "person", ""
            permission = Permission(next(self._ids), task.id, task.executor, what, why)
            self._answered = asyncio.get_running_loop().create_future()
            self._permission = self.state.permission = permission
            self.state.emit("permission", **permission.view())
            # Said short: a command read out in full is noise; the screen has it.
            flat = " ".join(what.split())
            short = flat if len(flat) <= SAY_CHARS else flat[:SAY_CHARS].rstrip() + "…"
            text = (_("{who} wants to: {what}. I ask because {why}. Allow?") if why
                    else _("{who} asks leave to make changes for this work. "
                           "It starts with: {what}. Allow?")
                    ).format(who=task.executor, what=short, why=why)
            self.hear(Message(text=text, channel=task.executor, person=False, verbatim=True))
            allowed = False
            try:
                try:
                    allowed = await asyncio.wait_for(
                        asyncio.shield(self._answered), self.permission_reminder)
                except TimeoutError:
                    self.hear(Message(
                        text=_("Still waiting: {who} asks leave. Allow?").format(
                            who=task.executor),
                        channel=task.executor, person=False, verbatim=True,
                    ))
                    allowed = await self._answered
            finally:
                if kind != "judge":
                    task.allowed = allowed
                    if allowed:
                        task.approved.add((what, detail))
                self._permission = self.state.permission = None
                self.state.emit("permission_closed", id=permission.id, allowed=allowed)
            return allowed, "person", why

    def permit(self, permission_id: int, allowed: bool) -> bool:
        """Answer the open question — by voice, by text, or by a button."""
        permission, answered = self._permission, self._answered
        if permission is None or permission.id != permission_id:
            return False
        if answered is not None and not answered.done():
            answered.set_result(bool(allowed))
        return True

    async def _question_of(self, task: Task, text: str) -> str:
        """An executor asking the person mid-work, in words.

        The answer is the person's own next message, caught from their lane
        — never a model's guess at what they would have said.
        """
        async with self._asking:
            asked = Question(next(self._ids), task.id, task.executor, text)
            self._spoken = asyncio.get_running_loop().create_future()
            self._question = self.state.question = asked
            self.state.emit("question", **asked.view())
            short = text if len(text) <= SAY_CHARS else text[:SAY_CHARS].rstrip() + "…"
            self.hear(Message(
                text=_("{who} asks: {what}").format(who=task.executor, what=short),
                channel=task.executor, person=False, verbatim=True,
            ))
            answer = ""
            try:
                answer = await asyncio.wait_for(self._spoken, QUESTION_TIMEOUT_S)
            except TimeoutError:
                logger.info("question %d: no answer", asked.id)
            finally:
                self._question = self.state.question = None
                self.state.emit("question_closed", id=asked.id, answer=answer)
            return answer

    def answer(self, question_id: int, text: str) -> bool:
        """The person's words for the open question."""
        asked, spoken = self._question, self._spoken
        if asked is None or asked.id != question_id:
            return False
        if spoken is not None and not spoken.done():
            spoken.set_result(str(text))
        return True

