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
    Gate, Input, Memory, Message, Model, Output,
    Permission, Question, SCOPES, Task, Tools, ask_detail, grant_key, public_result, restricted, tier_for,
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

HISTORY_TURNS = 24
CONTEXT_TURNS = 6
CONTEXTS_KEPT = 20
STOP_VERB = "stop_work"
# An unanswered question about a change is said once more after this long,
# and then waits as long as it takes: silence is not a no. Taken as one, it
# refused work the person was busy saying yes to (24 October).
PERMISSION_REMINDER_S = 60.0
# An executor's question waits this long; the agent's own idle guard is 5 min.
QUESTION_TIMEOUT_S = 240.0
SAY_CHARS = 70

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


class Core:
    def __init__(
        self,
        model: Model,
        *,
        memory: Memory | None = None,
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
        self.gate = gate
        self.names = names
        self.permission_reminder = permission_reminder
        self._judge = judge
        self._words = words or NoWords()
        self.state = State()
        self.port = _Port(self)
        # Models that keep no history of their own still get a room buffer;
        # a real one (``Chat``) owns it and this only delegates.
        self._history: list[dict] = []
        # What the model was last sent, whole: the page shows this and not
        # `system()`, because memory and the judge change it per turn.
        # Kept in memory only: it holds the person's words.
        self.last_context: dict | None = None
        self.contexts: deque[dict] = deque(maxlen=CONTEXTS_KEPT)
        self.inputs: dict[str, Input] = {}
        self.outputs: dict[str, Output] = {}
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
        # The assembly's way to cancel child runs; the core cannot know them.
        self.stop_runs: Callable[[], Awaitable[int]] | None = None
        self._permission: Permission | None = None
        self._answered: asyncio.Future | None = None
        self._answered_scope = "once"
        self._question: Question | None = None
        self._spoken: asyncio.Future | None = None
        self._asking = asyncio.Lock()
        self._taking = False
        self._tools: Tools | None = None
        self._turn_started: float | None = None
        self._first_word: float | None = None
        # A task-scoped yes belongs to the turn it was given in, not to the
        # process: a later talk asks again.
        self._turn_serial = 0
        self._gate_serial = -1
        self._gate_denied_serial = -1
        self._speaking_depth: dict[str, int] = {}

    # -- attaching parts --------------------------------------------------

    def add_input(self, part: Input) -> None:
        self.inputs[part.name] = part
        self.state.parts["inputs"] = sorted(self.inputs)

    def add_output(self, part: Output) -> None:
        self.outputs[part.name] = part
        self.state.parts["outputs"] = sorted(self.outputs)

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
        for part in (*self.inputs.values(), *self.outputs.values()):
            own = getattr(part, "controls", None)
            if own is not None:
                found[part.name] = dict(own)
        return found

    def control(self, part: str, name: str, value) -> dict:
        """Turn one of them. Raises KeyError for a part or a control that
        does not exist, ValueError for a value it cannot take."""
        for group in (self.inputs, self.outputs):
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
        if self._permission is not None:
            self.permit(self._permission.id, False)
        called_off = await self.stop_all()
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

    @property
    def history(self) -> list[dict]:
        """The conversation the model owns; a model without one gets a buffer."""
        owned = getattr(self.model, "history", None)
        return owned if isinstance(owned, list) else self._history

    def hydrate(self, messages: list[dict]) -> None:
        """Start the next process with the last turns, not an empty room."""
        kept = [{"role": m["role"], "content": m["content"]} for m in messages
                if isinstance(m, dict) and m.get("role") in {"user", "assistant"}
                and isinstance(m.get("content"), str) and m["content"]]
        seed = getattr(self.model, "seed_history", None)
        if callable(seed):
            seed(kept[-HISTORY_TURNS:])
        else:
            self._history[:] = kept[-HISTORY_TURNS:]

    def _started(self, channel: str) -> None:
        self._hearing.add(channel)
        if self._hold is None:
            pausable = [
                o for o in self.outputs.values()
                if self._is_output_speaking(o) and "pause" in o.abilities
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
            asyncio.create_task(self.stop_all())
        return True

    def _resume(self) -> None:
        hold, self._hold = self._hold, None
        for output in hold or ():
            output.resume()

    def _is_output_speaking(self, out: Output) -> bool:
        return bool(out.speaking or self._speaking_depth.get(out.name, 0) > 0)

    async def _speak_via(self, out: Output, pieces: AsyncIterator[str]) -> str:
        key = out.name
        self._speaking_depth[key] = self._speaking_depth.get(key, 0) + 1
        try:
            return await out.say(pieces)
        finally:
            depth = self._speaking_depth.get(key, 1) - 1
            if depth > 0:
                self._speaking_depth[key] = depth
            else:
                self._speaking_depth.pop(key, None)

    def _refresh(self) -> None:
        if any(self._is_output_speaking(o) for o in self.outputs.values()) and self._hold is None:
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
            and not any(self._is_output_speaking(o) for o in self.outputs.values())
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
            self.state.emit("heard", text=message.text, channel=message.channel, person=message.person)

        if self.words.is_halt(message.text, self.names):
            await self._halt(message)
            return
        if self._question is not None and self._spoken is not None:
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
                if self._turn is None or self._turn.done():
                    # A yes met with silence looks like not being heard.
                    await self._interrupt()
                    self._turn = asyncio.create_task(self._answer(Message(
                        text=_("Okay.") if verdict else _("Okay, I won't."),
                        channel=message.channel, reply_on=message.reply_on, verbatim=True,
                    )))
                else:
                    self._refresh()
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
            if self._is_output_speaking(output):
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
        if self._permission is not None:
            self.permit(self._permission.id, False)
        called_off = await self.stop_all()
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

    async def _say_verbatim(self, message: Message, out: Output | None = None) -> None:
        # Part of the conversation the model reads next turn: without «Зупинив.»
        # in it, it went on describing the work it had just been told to stop.
        out = out or self._output_for(message)
        self.history.append({"role": "assistant", "content": message.text})
        await self._say(out, message.text)
        said = {"text": message.text, "channel": out.name if out else "", "failed": None,
                "seconds": 0.0, "first": 0.0, "calls": 0, "looked": 0}
        await self._keep("assistant", message.text, said["channel"], said)
        self.state.emit("said", **said)

    async def _answer(self, message: Message) -> None:
        out = self._output_for(message)
        try:
            if message.verbatim:
                await self._say_verbatim(message, out)
                return
            await self._exchange(message, out)
        except Exception:
            # A failure anywhere in the turn still ends with words and an event.
            logger.exception("the turn could not be completed")
            await self._say_failure(out)
            await self._keep("assistant", _(FAILURE_LINE), out.name if out else "",
                             {"failed": "model", "seconds": 0.0, "first": 0.0, "calls": 0, "looked": 0})
        finally:
            self._turn = None if self._turn is asyncio.current_task() else self._turn
            self._refresh()
            self._wake.set()

    async def _exchange(self, message: Message, out: Output | None) -> None:
        self._turn_serial += 1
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
                    resume_thread=intr.get("thread_id"), channel=message.channel)
            else:
                if not judged and message.person:
                    self._clear_interrupt()
                reply, calls, outcome, broke = await self._voice(
                    out, messages, judged, channel=message.channel)
            if judged:
                if not reply and not calls:
                    # It chose silence. Nothing is kept: what was not
                    # said to it is not its to remember.
                    self.history.pop()
                    self.state.emit("overheard", text=message.text, channel=message.channel, why="chose silence")
                    return
                self.state.emit("heard", text=message.text, channel=message.channel)
                await self._keep("user", message.text, message.channel)
            if broke:
                failure, reply = "model", ""
            for call in (calls if outcome != "stopped" and not broke else []):
                spoken = await self._run_verb(call)
                if call.get("name") in self._acknowledging():
                    if reply:
                        continue
                    args = call.get("arguments")
                    worded = isinstance(args, dict) and args.get("say")
                    if call.get("name") != STOP_VERB and not worded:
                        continue
                if spoken:
                    reply = f"{reply} {spoken}".strip()
                    outcome = await self._say(out, spoken)
                    if outcome == "stopped":
                        break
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
        seconds = round(time.monotonic() - self._turn_started, 2) if self._turn_started is not None else 0.0
        first = round(self._first_word - self._turn_started, 2) if self._first_word is not None and self._turn_started is not None else 0.0
        said = {"text": recorded, "channel": out.name if out else "", "failed": failure,
                "seconds": seconds, "first": first, "calls": spent, "looked": 0}
        if recorded:
            await self._keep("assistant", recorded, said["channel"], said)
        self.state.emit("said", **said)

    async def _voice(
        self, out: Output | None, messages: list[dict], may_be_silent: bool = False,
        verbs: list[dict] | None = None, *, resume_answer: str | None = None,
        resume_thread: str | None = None, channel: str = "",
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
                if resume_answer is not None:
                    stream = self.model.resume(resume_answer, thread_id=resume_thread)
                else:
                    try:
                        stream = self.model.reply(
                            messages, schemas, channel=channel, is_urgent_voice=channel == "voice")
                    except TypeError:
                        stream = self.model.reply(messages, schemas)
                async for event in stream:
                    kind = event.get("type")
                    if kind == "acted":
                        continue
                    elif kind == "thinking":
                        chunk_t = str(event.get("text", ""))
                        if chunk_t:
                            self.state.emit("thinking", text=chunk_t)
                    elif kind == "interrupt":
                        if self._gate_denied_serial == self._turn_serial:
                            self._gate_denied_serial = -1
                            if not parts:
                                if out is not None:
                                    self.state.set_phase("speaking")
                                    if self._first_word is None:
                                        self._first_word = time.monotonic()
                                declined_line = _("Okay, I won't.")
                                decided = True
                                parts.append(declined_line)
                                yield declined_line
                            continue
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
                        self.state.emit("usage", **{k: v for k, v in event.items() if k != "type"})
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
            outcome = await self._speak_via(out, pieces())
        return "".join(parts).strip(), calls, outcome, broke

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
            if task.status == "running":
                if task.step:
                    line += f" — now: {task.step[:80]}"
                if task.run_id:
                    line += f"\n  run: {task.run_id}"
                steps = [step.strip() for step in task.plan.splitlines() if step.strip()]
                if steps:
                    line += "\n  plan:\n" + "\n".join(f"    {step}" for step in steps[:6])
            elif task.result:
                line += f"\n  result: {' '.join(task.result.split())[:400]}"
            lines.append(line)
        busy = sum(t.status == "running" for t in self.state.tasks.values())
        known = ("\n\nThe system's record of work (not your words). Running now: "
                 f"{busy}" + ("" if busy else " — you are doing nothing now")
                 + "." + ("\n" + "\n".join(lines) if lines else "")
                 + "\nWork exists only when it is in this record. A new request for "
                 "work is always a new skill call; saying it is handed over "
                 "without the call does nothing.") if self.state.tasks else ""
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
        return await self._speak_via(out, _one(text))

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
        started = time.monotonic()
        try:
            result, ok = await found[1](arguments), True
        except Exception:
            logger.exception("verb %s failed: %.200s", name, arguments)
            result, ok = _("That did not work. Try again."), False
        self.state.emit(
            "verb_result", name=name, arguments=arguments, ok=ok,
            ms=round((time.monotonic() - started) * 1000.0, 1),
            result=public_result(arguments, result),
        )
        return result

    # -- work -------------------------------------------------------------

    async def stop_task(self, task_id: int) -> bool:
        job = self._jobs.pop(task_id, None)
        cancelled = job is not None and not job.done()
        if cancelled:
            job.cancel()
        task = self.state.tasks.get(task_id)
        if task is not None and task.status == "running":
            cancel = getattr(self._tools, "cancel", None)
            if cancel is not None:
                try:
                    cancelled = bool(await cancel(task)) or cancelled
                except Exception:
                    logger.exception("could not stop task %s", task_id)
            if cancelled:
                task.status, task.result, task.ended = "stopped", _("Stopped."), time.time()
                self.state.emit("task", **task.view())
        # A question still waiting for this work is answered for it: no.
        # Hands across the door wait on it outside the job, and a question
        # that never times out would hold them for good.
        if self._permission is not None and self._permission.task == task_id:
            self.permit(self._permission.id, False)
        return cancelled

    async def stop_all(self) -> int:
        """Call off everything in flight. «Стоп» has to mean stop."""
        running = {
            task.id for task in self.state.tasks.values() if task.status == "running"
        }
        ids = set(self._jobs) | running
        done = await asyncio.gather(*(self.stop_task(i) for i in ids), return_exceptions=True)
        called_off = sum(1 for result in done if result is True)
        if self.stop_runs is not None:
            try:
                called_off += await self.stop_runs()
            except Exception:
                logger.exception("could not stop child runs")
        return called_off

    async def steer_task(self, task_id: int, text: str) -> bool:
        """Send the person's words into a running task, through its part."""
        task = self.state.tasks.get(task_id)
        if task is None or task.status != "running":
            return False
        steer = getattr(self._tools, "steer", None)
        if steer is None:
            return False
        try:
            return bool(await steer(task, text))
        except Exception:
            logger.exception("could not steer task %s", task_id)
            return False

    async def interrupt_task(self, task_id: int) -> bool:
        """Cut a running task's current turn short, through its part."""
        task = self.state.tasks.get(task_id)
        if task is None or task.status != "running":
            return False
        interrupt = getattr(self._tools, "interrupt", None)
        if interrupt is None:
            return False
        try:
            interrupted = bool(await interrupt(task))
        except Exception:
            logger.exception("could not interrupt task %s", task_id)
            return False
        if interrupted:
            task.status, task.result, task.ended = "stopped", _("Interrupted."), time.time()
            self.state.emit("task", **task.view())
            if self._permission is not None and self._permission.task == task_id:
                self.permit(self._permission.id, False)
        return interrupted

    def report_skill_task(self, pid: str, job_id: int | None, request: str, status: str,
                          result: str = "", step: str = "", run: str = "",
                          plan: str = "") -> int:
        task = self.state.tasks.get(job_id) if job_id is not None else None
        if task is None:
            task = Task(next(self._ids), request, pid, status="running", started=time.time())
            self.state.tasks[task.id] = task
        if run:
            task.run_id = run
        if plan:
            task.plan = plan
        if status == "running":
            task.step = step
            self.state.emit("task", **task.view())
        else:
            task.status, task.result, task.ended = status, result, time.time()
            self.state.emit("task", **task.view(), news=result)
        return task.id

    async def ask_skill_permission(self, pid: str, job_id: int, what: str, kind: str = "change",
                                   detail: str = "", scope: str = "once",
                                   tier: str = "") -> tuple[bool, str, str]:
        task = self.state.tasks.get(job_id) or Task(job_id or next(self._ids), what, pid)
        return await self._ask(task, what, kind, detail, scope=scope, tier=tier)

    async def ask_skill_question(self, pid: str, job_id: int, question: str) -> str:
        return await self._question_of(self.state.tasks.get(job_id) or Task(job_id or next(self._ids), question, pid), question)

    # -- permission -------------------------------------------------------

    def _granted(self, executor: str, tier: str, what: str, detail: str) -> bool:
        """Whether a session-wide yes covers this exact action; write covers read."""
        if grant_key(executor, tier, what, detail) in self.state.grants:
            return True
        return tier == "read" and grant_key(executor, "write", what, detail) in self.state.grants

    async def ask_action(self, what: str, detail: str, tier: str = "write") -> tuple[bool, str]:
        """Ask the person for a brain-gated tool call, with the same scopes."""
        task = getattr(self, "_gate_task", None)
        if task is None or getattr(self, "_gate_serial", -1) != self._turn_serial:
            executor = "voice" if "voice" in self.outputs else "screen"
            task = Task(0, what, executor, status="running")
            self._gate_task = task
            self._gate_serial = self._turn_serial
        try:
            allowed, _by, why = await self._ask(task, what, tier, detail)
        finally:
            # A no holds for one call, not for the whole gate task.
            task.allowed = None
        if not allowed:
            self._gate_denied_serial = self._turn_serial
        return allowed, why

    async def ask_child(self, what: str, detail: str, tier: str = "write",
                        *, wait_s: float | None = 240.0) -> tuple[bool, str]:
        """Ask for a child's action on its own task: its no holds no other child.
        Background work may not hold the single gate open forever, so it
        stops waiting after *wait_s* and treats silence as no."""
        executor = "voice" if "voice" in self.outputs else "screen"
        task = Task(0, what, executor, status="running")
        try:
            allowed, _by, why = await self._ask(task, what, "change", detail, tier=tier, wait_s=wait_s)
        finally:
            task.allowed = None
        return allowed, why

    async def _say_prompt(self, text: str, channel: str) -> None:
        msg = Message(text=text, channel=channel, person=False, verbatim=True)
        if self._turn is not None and not self._turn.done():
            await self._say_verbatim(msg)
        else:
            self.hear(msg)

    async def _ask(self, task: Task, what: str, kind: str,
                   detail: str = "", *, scope: str = "once",
                   tier: str = "", wait_s: float | None = None) -> tuple[bool, str, str]:
        """Reading is free; a change waits for the person's yes, unless the
        gate finds it plainly what they asked for, or a yes already covers
        it for this action or this session. The yes is caught by code from
        the person's own lane, never read out of a model's reply.
        Returns (allowed, by whom, why)."""
        tier = tier_for(kind, tier)
        detail = ask_detail(tier, what, detail)
        scope = scope if scope in SCOPES else "once"
        secret = restricted(detail)
        if tier == "read" and not secret:
            return True, "person", ""
        if not secret:
            if (what, detail) in task.approved:
                return True, "person", ""
            if self._granted(task.executor, tier, what, detail):
                return True, "person", ""
        why = ""
        if not secret and kind == "judge" and self.gate is not None:
            try:  # a gate that fails has said: ask
                allowed, why = await self.gate.decide(task, self.history[-CONTEXT_TURNS:], what, detail)
            except Exception:
                logger.exception("the gate failed on %.80s — asking", what)
                allowed, why = False, _("the judge did not answer")
            self.state.emit("judged", task=task.id, what=what, allowed=allowed, why=why)
            if allowed:
                return True, "judge", why
        async with self._asking:
            # A no holds for the task. A different action is a new question.
            if kind != "judge" and task.allowed is False:
                return False, "person", ""
            permission = Permission(next(self._ids), task.id, task.executor, what, why, detail=detail, tier=tier)
            self._answered_scope = scope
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
            allowed = False
            try:
                await self._say_prompt(text, task.executor)
                try:
                    allowed = await asyncio.wait_for(asyncio.shield(self._answered), self.permission_reminder)
                except TimeoutError:
                    await self._say_prompt(
                        _("Still waiting: {who} asks leave. Allow?").format(who=task.executor),
                        task.executor,
                    )
                    if wait_s is None:
                        allowed = await self._answered
                    else:
                        try:
                            allowed = await asyncio.wait_for(asyncio.shield(self._answered), wait_s)
                        except TimeoutError:
                            allowed = False
                            why = _("nobody answered in time")
            finally:
                if kind != "judge":
                    task.allowed = allowed
                if allowed and not secret:
                    if self._answered_scope == "task":
                        task.approved.add((what, detail))
                    elif self._answered_scope == "session":
                        self.state.grants.add(grant_key(task.executor, tier, what, detail))
                self._permission = self.state.permission = None
                self.state.emit("permission_closed", id=permission.id, allowed=allowed)
            return allowed, "person", why

    def permit(self, permission_id: int, allowed: bool, scope: str = "") -> bool:
        """Answer the open question — by voice, by text, or by a button."""
        permission, answered = self._permission, self._answered
        if permission is None or permission.id != permission_id:
            return False
        if scope in SCOPES:
            self._answered_scope = scope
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
            self.hear(Message(text=_("{who} asks: {what}").format(who=task.executor, what=short),
                              channel=task.executor, person=False, verbatim=True))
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

