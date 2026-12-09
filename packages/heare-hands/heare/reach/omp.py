"""omp as the executor transport: one process, JSON frames over stdio.

``omp --mode rpc`` is omp's own embedding protocol — the same surface its
SDKs use. A long-lived child speaks one JSON object per line on stdin, and
answers on stdout. Everything the hands need is there: a prompt that
streams while it is written, a permission asked before a change
(``extension_ui_request`` with a ``select``), a stop (``abort``), the
agent's own plan (``todoPhases`` in ``get_state``), the bill
(``get_session_stats``), and a way back to the person (``set_host_tools``
+ ``host_tool_call``).

One process serves one session. The hands run one task at a time, so a
fresh process per task is the natural shape; a session is continued with
``switch_session`` and listed by reading the session store under
``~/.omp/agent/sessions/<cwd-slug>/``.

Frames we send are never chunked: answers stay under ``maxFrameBytes``
(1 MiB), so protocol version 1 is enough.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import os
import signal
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("heare.reach.omp")

# A process that cannot say ``ready`` in this long is not started.
START_S = 60.0
# How long one command's answer may take before it is called lost.
CALL_S = 60.0

# What an approval is called in words fit to be said aloud. omp's select
# titles say the tool by name (``bash``, ``write``, ``edit``, ``delete``).
_KINDS = {"bash": "execute", "edit": "edit", "write": "edit", "delete": "delete",
          "move": "move", "read": "read", "webfetch": "fetch", "websearch": "read",
          "grep": "read", "glob": "read", "list": "read", "lsp": "read"}


class OmpError(RuntimeError):
    """The process answered with an error, or went away."""


@dataclass
class Event:
    """One thing that happened in a turn, as a voice would narrate it.

    ``kind`` is ``text`` (a piece of the reply), ``thought``, ``tool`` (the
    agent started doing something; ``text`` is its title), or ``tool_done``.
    ``t`` is seconds since the prompt was sent.
    """

    kind: str
    text: str
    t: float


# Given the session and the request, answer "allow" or "reject".
Decide = Callable[["Session", dict], Awaitable[str]]
Asked = Callable[["Session", str], Awaitable[str]]
Shown = Callable[[dict], Awaitable[str]]


def split_model(model: str) -> dict[str, str]:
    """``provider/model`` as omp spells it, or {} when it is not one."""
    provider, sep, name = model.partition("/")
    if not sep or not provider or not name:
        return {}
    return {"provider": provider, "modelId": name}


def _tool_text(part: dict) -> str:
    """A tool step in one line: what it is, and what it is doing if it says."""
    title = str(part.get("toolName") or part.get("tool") or "tool")
    args = part.get("args")
    args = args if isinstance(args, dict) else {}
    detail = next(
        (" ".join(str(args[key]).split()) for key in
         ("command", "path", "pattern", "query", "file_path", "filePath")
         if isinstance(args.get(key), str) and args[key].strip()),
        "",
    )
    text = f"{title} · {detail}" if detail else title
    return text[:119] + "…" if len(text) > 120 else text


@dataclass
class Session:
    """One conversation with omp: the process is the session."""

    agent: "Agent"
    id: str
    on_event: Callable[[Event], None] | None = None

    status: str = "idle"  # running · done · cancelled · failed
    text: str = ""
    answer: str = ""
    events: list[Event] = field(default_factory=list)
    total: float | None = None
    _started: float = 0.0
    _cancelled: bool = False
    _idle: asyncio.Event = field(default_factory=asyncio.Event)
    _settled: asyncio.Event = field(default_factory=asyncio.Event)

    async def prompt(self, text: str) -> str:
        """Send one prompt and wait for the turn to end. Returns the reply.

        ``prompt_result`` means the agent yielded; ``session_settled`` means
        the session is really done (background jobs included). We report
        completion only after the latter.
        """
        self.text, self.answer, self.events = "", "", []
        self.status = "running"
        self._cancelled = False
        self._idle.clear()
        self._settled.clear()
        self._started = time.monotonic()
        self.agent._current = self
        try:
            result = await self.agent._prompt(text)
            status = str(result.get("status") or "")
            if status == "error":
                error = result.get("error") or {}
                message = str(error.get("message") or status) \
                    if isinstance(error, dict) else str(error or status)
                self.status = "failed"
                raise OmpError(f"{self.agent.name}: {message}")
            if status == "aborted":
                self.status = "cancelled"
            else:
                self.status = "finishing"
                if not bool(result.get("sessionSettled")):
                    await self._settled.wait()
                self.status = "done"
        except asyncio.CancelledError:
            self.status = "cancelled"
            raise
        except OmpError:
            self.status = "failed"
            raise
        finally:
            self.total = time.monotonic() - self._started
            self.agent._current = None
        # The authoritative last assistant text, asked after the turn so the
        # streamed deltas do not have to be reassembled.
        self.answer = await self.agent._last_text()
        return self.answer or self.text

    async def cancel(self) -> None:
        """Tell omp to stop the turn."""
        self._cancelled = True
        with contextlib.suppress(OmpError):
            await self.agent._command({"type": "abort"})

    async def steer(self, text: str) -> None:
        """Say something into the turn that is already running."""
        await self.agent._command({"type": "steer", "message": text})

    async def follow_up(self, text: str) -> None:
        """Give the agent the next piece of work once this turn yields."""
        await self.agent._command({"type": "follow_up", "message": text})

    async def abort_and_prompt(self, text: str) -> None:
        """Interrupt the turn that is running and start one with ``text``."""
        await self.agent._command({"type": "abort_and_prompt", "message": text})

    async def set_modes(
        self,
        *,
        steering: str = "one-at-a-time",
        follow_up: str = "one-at-a-time",
        interrupt: str = "immediate",
    ) -> None:
        """How omp queues what arrives while the agent is working."""
        for command, mode in (
            ("set_steering_mode", steering),
            ("set_follow_up_mode", follow_up),
            ("set_interrupt_mode", interrupt),
        ):
            await self.agent._command({"type": command, "mode": mode})

    def stopped(self) -> None:
        """The process is gone: whatever turn was running cannot go on."""
        self._cancelled = True
        self._idle.set()
        self._settled.set()

    async def todo(self) -> list[dict]:
        """The agent's own plan, flattened from ``todoPhases`` to one step a line."""
        state = await self.agent._state()
        phases = state.get("todoPhases")
        if not isinstance(phases, list):
            return []
        steps: list[dict] = []
        for phase in phases:
            if not isinstance(phase, dict):
                continue
            for task in phase.get("tasks") or []:
                if isinstance(task, dict) and task.get("content"):
                    steps.append({
                        "content": str(task["content"]),
                        "status": str(task.get("status") or ""),
                    })
        return steps

    async def fork(self) -> "Session":
        """A branch of this session: the same history, its own future."""
        found = await self.agent._command({"type": "fork"})
        data = found.get("data") if isinstance(found, dict) else {}
        if not isinstance(data, dict) or not data.get("sessionId"):
            raise OmpError(f"omp made no fork: {found}")
        return Session(self.agent, str(data["sessionId"]))


class Agent:
    """One omp process, spoken to over stdio RPC frames."""

    def __init__(
        self,
        name: str = "omp",
        *,
        on_permission: Decide,
        on_question: Asked | None = None,
        show: Shown | None = None,
        cwd: str | Path | None = None,
        stderr: str | Path | None = None,
        command: list[str] | None = None,
        env: dict[str, str] | None = None,
        tap: Callable[[str, dict], None] | None = None,
    ) -> None:
        self.name = name
        self.command = command or ["omp", "--mode", "rpc", "--approval-mode", "write"]
        self._env = env
        self._tap = tap
        self.cwd = str(Path(cwd or Path.home()).resolve())
        self._decide = on_permission
        self._asked = on_question
        self._show = show
        self._stderr = stderr
        self._stderr_file = None
        self._proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task | None = None
        self._ids = itertools.count(1)
        self._pending: dict[str, asyncio.Future] = {}
        self._current: Session | None = None
        self._host_tools_sent = False

    # -- lifecycle ------------------------------------------------------

    @property
    def alive(self) -> bool:
        """True while the process is still there to answer."""
        return self._proc is not None and self._proc.returncode is None

    async def start(self) -> None:
        t0 = time.monotonic()
        Path(self.cwd).mkdir(parents=True, exist_ok=True)
        self._stderr_file = open(self._stderr, "ab") if self._stderr else None
        err = self._stderr_file or asyncio.subprocess.DEVNULL
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self.command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=err,
                env=self._env,
                cwd=self.cwd,
                start_new_session=True,
                limit=2**24,
            )
            loop = asyncio.get_running_loop()
            self._pending["__ready__"] = loop.create_future()
            self._reader = asyncio.create_task(self._read(), name=f"omp-{id(self)}")
            await asyncio.wait_for(self._ready(), START_S)
        except BaseException:
            await self.close()
            raise
        self.startup = time.monotonic() - t0
        await self._offer_host_tools()

    async def close(self) -> None:
        current, self._current = self._current, None
        if current is not None:
            current.stopped()
        proc, self._proc = self._proc, None
        if self._reader is not None:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._reader
            self._reader = None
        if proc is not None and proc.returncode is None:
            # Closing stdin tells omp to finish and save; a stuck one is killed.
            with contextlib.suppress(OSError):
                proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except TimeoutError:
                self._signal_group(proc, signal.SIGKILL)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(proc.wait(), 2)
        if self._stderr_file is not None:
            with contextlib.suppress(OSError):
                self._stderr_file.close()
            self._stderr_file = None

    @staticmethod
    def _signal_group(proc: asyncio.subprocess.Process, sig: int) -> None:
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            with contextlib.suppress(ProcessLookupError):
                proc.send_signal(sig)

    # -- frames ---------------------------------------------------------

    def _send(self, frame: dict) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise OmpError(f"{self.name} is not running")
        self._tapped("out", frame)
        proc.stdin.write((json.dumps(frame) + "\n").encode("utf-8"))

    async def _ready(self) -> dict:
        """Wait for the first frame: ``ready``, or an early death."""
        fut = self._pending.get("__ready__")
        if fut is None:
            raise OmpError(f"{self.name} was not started")
        try:
            return await asyncio.wait_for(asyncio.shield(fut), START_S)
        except TimeoutError:
            raise OmpError(f"{self.name} did not come up in {int(START_S)} s") from None

    def _new_id(self) -> str:
        return f"c{next(self._ids)}"

    async def _command(self, frame: dict) -> dict:
        """Send a command and await its ``response`` frame."""
        frame = dict(frame)
        frame["id"] = self._new_id()
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending[frame["id"]] = fut
        self._send(frame)
        try:
            return await asyncio.wait_for(asyncio.shield(fut), CALL_S)
        except TimeoutError:
            raise OmpError(f"{self.name} did not answer {frame.get('type')}") from None

    async def _prompt(self, text: str) -> dict:
        """Send a prompt and await its ``prompt_result`` frame.

        No fixed wall clock here: a coding turn can legitimately run for
        minutes. Liveness belongs to the caller's idle/total guard, and a
        dead process fails every pending future in ``_read``.
        """
        pid = self._new_id()
        key = "__prompt__:" + pid
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending[key] = fut
        self._send({"id": pid, "type": "prompt", "message": text})
        try:
            return await asyncio.shield(fut)
        finally:
            self._pending.pop(key, None)
            if not fut.done():
                fut.cancel()

    async def _state(self) -> dict:
        found = await self._command({"type": "get_state"})
        data = found.get("data") if isinstance(found, dict) else {}
        return data if isinstance(data, dict) else {}

    async def state(self) -> dict:
        """The session state, as omp knows it — id, file, model, todos."""
        return await self._state()

    async def stats(self) -> dict:
        """The bill and token counts for this session."""
        found = await self._command({"type": "get_session_stats"})
        data = found.get("data") if isinstance(found, dict) else {}
        return data if isinstance(data, dict) else {}

    async def session(
        self, on_event: Callable[[Event], None] | None = None
    ) -> Session:
        """A fresh session: one process, one session, so a new turn starts
        clean with ``new_session`` and only its id is asked after."""
        await self._command({"type": "new_session"})
        state = await self._state()
        session_id = str(state.get("sessionId") or f"session-{self._new_id()}")
        session = Session(self, session_id, on_event)
        return session

    async def open_session(
        self, session_file: str, on_event: Callable[[Event], None] | None = None
    ) -> Session:
        """Bind to a saved session and continue it."""
        if session_file:
            await self._command({"type": "switch_session",
                                 "sessionPath": session_file})
        state = await self._state()
        session_id = str(state.get("sessionId") or f"session-{self._new_id()}")
        return Session(self, session_id, on_event)

    def _turn(self) -> Session:
        session = self._current
        if session is None:
            raise OmpError(f"{self.name}: no running session")
        return session

    async def steer(self, text: str) -> None:
        await self._turn().steer(text)

    async def follow_up(self, text: str) -> None:
        await self._turn().follow_up(text)

    async def abort_and_prompt(self, text: str) -> None:
        await self._turn().abort_and_prompt(text)

    async def _last_text(self) -> str:
        found = await self._command({"type": "get_last_assistant_text"})
        data = found.get("data") if isinstance(found, dict) else {}
        return str((data or {}).get("text") or "")

    async def _offer_host_tools(self) -> None:
        """The agent's way back to the person: one host tool — ``heare_show``."""
        if self._show is None or self._host_tools_sent:
            return
        await self._command({
            "type": "set_host_tools",
            "tools": [{
                "name": "heare_show",
                "description": (
                    "Show the person something in the chat: a small html card or a "
                    "link. Use it when a picture is worth more than words — a table, "
                    "a diff, a chart, a page you made. The card is drawn beside the "
                    "conversation; do not repeat its contents in your answer."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "html": {"type": "string", "description": "The card's body, as html."},
                        "url": {"type": "string", "description": "A page to link instead of a card."},
                        "title": {"type": "string", "description": "The card's name."},
                        "say": {"type": "string", "description": "One short sentence about what it shows."},
                    },
                },
            }],
        })
        self._host_tools_sent = True

    # -- the stream -----------------------------------------------------

    async def _read(self) -> None:
        """Read frames forever and hand them where they belong."""
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                try:
                    frame = json.loads(line.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue  # a stray line, not a frame
                if isinstance(frame, dict):
                    self._dispatch(frame)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — a stream that ends is not a crash
            pass
        # The stream ended: omp went away. Every open request is unknown.
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(OmpError(f"{self.name} went away"))
        self._pending.clear()

    def _dispatch(self, frame: dict) -> None:
        self._tapped("in", frame)
        kind = str(frame.get("type") or "")
        if kind == "ready":
            fut = self._pending.pop("__ready__", None)
            if fut is not None and not fut.done():
                fut.set_result(frame)
            return
        if kind == "response":
            fut = self._pending.pop(str(frame.get("id") or ""), None)
            if fut is not None and not fut.done():
                if frame.get("success"):
                    fut.set_result(frame)
                else:
                    fut.set_exception(OmpError(str(frame.get("error") or "failed")))
            return
        if kind == "prompt_result":
            fut = self._pending.pop("__prompt__:" + str(frame.get("id") or ""), None)
            if fut is not None and not fut.done():
                fut.set_result(frame)
            return
        session = self._current
        if session is None:
            return
        if kind == "session_settled":
            session._settled.set()
            self._emit(session, Event("settled", "", self._elapsed(session)))
        elif kind == "message_update":
            self._on_delta(session, frame)
        elif kind == "tool_execution_start":
            self._emit(session, Event("tool", _tool_text(frame), self._elapsed(session)))
        elif kind == "tool_execution_end":
            self._emit(session, Event("tool_done", _tool_text(frame), self._elapsed(session)))
        elif kind == "extension_ui_request":
            asyncio.create_task(self._answer_request(session, frame))
        elif kind == "host_tool_call":
            asyncio.create_task(self._answer_host_tool(frame))

    def _elapsed(self, session: Session) -> float:
        return time.monotonic() - session._started

    def _emit(self, session: Session, event: Event) -> None:
        session.events.append(event)
        if session.on_event:
            session.on_event(event)

    def _on_delta(self, session: Session, frame: dict) -> None:
        event = frame.get("assistantMessageEvent")
        if not isinstance(event, dict):
            return
        kind = str(event.get("type") or "")
        if kind == "text_delta":
            delta = str(event.get("delta") or "")
            if delta:
                session.text += delta
                self._emit(session, Event("text", delta, self._elapsed(session)))
        elif kind == "thinking_delta":
            said = str(event.get("delta") or "")
            if said:
                self._emit(session, Event("thought", said, self._elapsed(session)))

    # -- requests from omp ----------------------------------------------

    async def _answer_request(self, session: Session, frame: dict) -> None:
        """An approval or a dialog: weigh it, answer one act at a time."""
        method = str(frame.get("method") or "")
        rid = str(frame.get("id") or "")
        if method == "select":
            verdict = await self._weigh(session, frame)
            option = "Approve" if verdict == "allow" else "Deny"
            await self._reply({"type": "extension_ui_response", "id": rid,
                               "value": option})
        elif method == "ask":
            questions = frame.get("questions")
            questions = questions if isinstance(questions, list) else []
            answers: list[str] = []
            for question in questions:
                text = str((question or {}).get("question") or "")
                said = ""
                if session is not None and self._asked is not None:
                    with contextlib.suppress(Exception):
                        said = await self._asked(session, text)
                answers.append(said)
            await self._reply({"type": "extension_ui_response", "id": rid,
                               "answers": answers})
        else:
            # A confirm, input, editor or form: no decision worth the wire.
            await self._reply({"type": "extension_ui_response", "id": rid,
                               "cancelled": True})

    async def _weigh(self, session: Session, frame: dict) -> str:
        """An approval select, as the request a person is owed words for."""
        request = _as_request(frame)
        if session is None:
            return "reject"
        try:
            return await self._decide(session, request)
        except Exception:  # noqa: BLE001 — a desk that fails says no
            return "reject"

    async def _answer_host_tool(self, frame: dict) -> None:
        """The agent called ``heare_show``: carry it through, never fatal."""
        rid = str(frame.get("id") or "")
        args = frame.get("arguments")
        args = args if isinstance(args, dict) else {}
        said = "Failed: nothing to show."
        if self._show is not None:
            with contextlib.suppress(Exception):
                said = await self._show(args)
        await self._reply({"type": "host_tool_result", "id": rid,
                           "result": {"content": [{"type": "text", "text": said}]}})

    async def _reply(self, frame: dict) -> None:
        with contextlib.suppress(OmpError):
            self._send(frame)

    def _tapped(self, direction: str, message: dict) -> None:
        if self._tap is None:
            return
        try:
            self._tap(direction, message)
        except Exception:  # noqa: BLE001 — a watcher's failure is not the agent's
            pass


async def login(
    command: list[str],
    provider: str,
    env: dict[str, str] | None,
    *,
    on_open: Callable[[str, str], Awaitable[None]] | None = None,
    on_key: Callable[[str, str], Awaitable[str]] | None = None,
) -> tuple[bool, str]:
    """Drive omp's sign-in for one provider over a throwaway RPC process.

    omp asks three things while it signs in: ``open_url`` (a page the person
    should visit), ``input`` (a key they must paste back), and then the
    ``login`` response says whether it worked. Everything else omp sends —
    ``setWidget``, ``notify`` — is acknowledged and ignored.

    Returns ``(ok, detail)``; ``detail`` is the error when not ok, else
    "signed in".
    """
    proc = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=env, start_new_session=True,
        limit=2**24,
    )
    try:
        ready = await proc.stdout.readline()
        if not ready:
            return False, "omp did not come up"
        proc.stdin.write(json.dumps({"id": "l", "type": "login",
                                     "providerId": provider}).encode() + b"\n")
        await proc.stdin.drain()
        while True:
            line = await proc.stdout.readline()
            if not line:
                return False, "omp went away"
            try:
                frame = json.loads(line)
            except ValueError:
                continue
            kind = str(frame.get("type") or "")
            if kind == "extension_ui_request":
                rid = str(frame.get("id") or "")
                method = str(frame.get("method") or "")
                reply: dict = {"type": "extension_ui_response", "id": rid}
                if method == "open_url" and on_open is not None:
                    await on_open(str(frame.get("url") or ""),
                                   str(frame.get("instructions") or ""))
                    reply["cancelled"] = True
                elif method == "input" and on_key is not None:
                    value = await on_key(str(frame.get("title") or ""),
                                         str(frame.get("placeholder") or ""))
                    reply["value"] = value
                else:
                    reply["cancelled"] = True
                proc.stdin.write(json.dumps(reply).encode() + b"\n")
                await proc.stdin.drain()
            elif kind == "response" and frame.get("command") == "login":
                if frame.get("success"):
                    return True, "signed in"
                return False, str(frame.get("error") or "login failed")
    finally:
        with contextlib.suppress(OSError, BrokenPipeError):
            proc.stdin.close()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), 5)


def _as_request(frame: dict) -> dict:
    """An approval select, as the tool call a person is owed words for.

    omp's select title is ``Allow tool: bash\nCommand: …`` — the tool name
    on the first line, the act's detail after it. Everything ``agents._decide``
    weighs (the never-list, the mode, the judge) reads this shape.
    """
    title = str(frame.get("title") or "").strip()
    first, _, rest = title.partition("\n")
    tool = first.removeprefix("Allow tool: ").strip() if first.startswith("Allow tool: ") else ""
    raw: dict[str, Any] = {}
    for line in rest.splitlines():
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip()
        if key in ("command", "path", "file_path", "filepath", "content", "query",
                   "pattern"):
            raw[key] = value
    kind = _KINDS.get(tool, tool or "tool")
    return {"toolCall": {
        "title": tool or title,
        "kind": kind,
        "rawInput": raw,
    }}
