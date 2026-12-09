"""The hands body: the agent that does the work, connected over the door.

    uv run python -m heare.cli_hands

A body, not the brain: it holds no memory and decides nothing. It claims a
piece of work, drives omp's process through it, asks about changes, and
returns what came of it. Stop it and the brain keeps running.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import contextlib
import getpass
import logging
import os
import socket
import subprocess
import sys
import time
import webbrowser
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from heare import keys, layout, logs, part
from heare.config import Settings, machine_host
from heare.reach import changes, omp, runner
from heare.reach.agents import KNOWN as AGENTS, MODE, MODES, Agent
from heare.reach.terminal import Terminal
from heare.core.i18n import N_, _

logger = logging.getLogger("heare.hands")

# A card is drawn once; a page that is slow to take it must not hold the
# work's result behind it.
SHOW_S = 20.0

# run() returns this when the person changed the runner: main() starts the
# hands again, so the agent is built once from settings, never patched live.
RESTART = -1

# Which control sets which setting. The hands own their runner; the page only
# draws what is declared here and hands the person's choice back.
_SETTINGS = {
    "mode": "executor_mode",
    "type": "executor",
    "binary": "executor_binary",
    "model": "executor_model",
    "auth": "executor_auth",
    "auth_env": "executor_auth_env",
    "session": "executor_session",
    "cwd": "executor_cwd",
}


def _short(value: object, width: int = 70) -> str:
    text = " ".join(str(value).split())
    return text[:width] + "…" if len(text) > width else text


# A stream's names are long; the card has one line for each.
_SHORT = {
    "prompt": "prompt", "abort": "stop", "set_host_tools": "show",
    "message_update": "delta", "tool_execution_start": "tool",
    "tool_execution_end": "done", "extension_ui_request": "ask",
    "prompt_result": "done", "session_settled": "settled",
    "response": "ok", "ready": "ready",
}


def _line(direction: str, message: dict) -> str:
    """One call or one event, as a person reads it."""
    arrow = "→" if direction == "out" else "←"
    if direction == "out":
        kind = str(message.get("type") or "?")
        detail = str(message.get("message") or message.get("sessionPath") or "")[:60]
        return (f"{arrow} {kind}" + (f" · {_short(detail)}" if detail else "")).rstrip()
    kind = _SHORT.get(str(message.get("type") or "?"),
                      str(message.get("type") or "?"))
    detail = ""
    event = message.get("assistantMessageEvent")
    if isinstance(event, dict) and event.get("type") == "text_delta":
        detail = str(event.get("delta") or "")
    elif message.get("method") == "select":
        detail = str(message.get("title") or "")
    return f"{arrow} {kind}" + (f" · {_short(detail)}" if detail else "")


# What a step of the agent's own plan looks like on the card.
_MARKS = {"completed": "✓", "in_progress": "▸", "cancelled": "—"}


def _todo_lines(todo: list[dict]) -> str:
    """The agent's plan, one line a step, as a person reads it."""
    return "\n".join(
        f"{_MARKS.get(str(step.get('status') or ''), '•')} {step.get('content')}"
        for step in todo if step.get("content")
    )


def _price(cost: float, used: int, size: int = 0) -> str:
    """What the last turn cost, and how many tokens went into it."""
    if not cost and not used:
        return ""
    tokens = f"{used // 1000}k" if used >= 1000 else str(used)
    if not cost:
        return tokens
    if not size:
        return f"${cost:.4f} · {tokens}"
    window = f"{size // 1_000_000}M" if size >= 1_000_000 else f"{size // 1000}k"
    return f"${cost:.4f} · {tokens} / {window}"


def _kind(settings: Settings) -> str:
    kind = str(settings.executor or "omp").strip()
    return kind if kind in runner.KNOWN else "omp"


def _settings_ui(settings: Settings, sessions: list[dict] | None = None) -> list[dict]:
    """The runner's settings as controls, read on this machine."""
    kind = _kind(settings)
    binary = str(settings.executor_binary or "").strip()
    resolved = runner.resolve(binary or runner.KNOWN[kind]["binary"])
    model = str(settings.executor_model or "").strip()
    auth = str(settings.executor_auth or "login").strip()
    auth_env = str(settings.executor_auth_env or "").strip()

    runners = [{"value": name, "label": entry["label"]}
               for name, entry in runner.KNOWN.items()]
    ui: list[dict] = [
        {"name": "type", "kind": "choice" if len(runners) > 1 else "label",
         "label": N_("Type"), "value": kind, **({"options": runners} if len(runners) > 1 else {})},
        {"name": "binary", "kind": "text", "label": N_("Binary"), "value": binary,
         "hint": N_("empty — find it yourself")},
        {"name": "cwd", "kind": "text", "label": N_("Folder"),
         "value": str(settings.executor_cwd or ""),
         "hint": N_("empty — ~/heare-work; a real project folder works too")},
        {"name": "found", "kind": "label", "label": N_("Found"),
         "value": resolved or N_("not found")},
        {"name": "home", "kind": "label", "label": N_("Home"),
         "value": str(runner.agent_home())},
    ]
    ui.append({"name": "model", "kind": "text", "label": N_("Model"),
               "value": model, "hint": N_("empty — omp's own default")})
    ui.append({"name": "auth", "kind": "choice", "label": N_("Sign-in"), "value": auth,
               "options": [{"value": "login", "label": N_("CLI login")},
                           {"value": "key", "label": N_("Own token")}]})
    options = [{"value": "", "label": N_("the last one")}] + [
        {"value": str(item.get("id") or ""),
         "label": f"{item.get('title') or _short(item.get('id') or '')} · {_when(item)}"}
        for item in sessions or [] if item.get("id")]
    ui.append({"name": "session", "kind": "choice",
               "label": N_("Continue"), "value": str(settings.executor_session or ""),
               "options": options})
    if auth == "key":
        source = keys.source(auth_env) if auth_env else None
        missing = (f"missing on {socket.gethostname()}: heare-cli-hands key {auth_env}"
                   if auth_env else N_("pick a key"))
        ui += [
            {"name": "auth_env", "kind": "choice", "label": N_("Key"),
             "value": auth_env,
             "options": [{"value": "", "label": "—"}]
             + [{"value": name, "label": name} for name in keys.NAMES]},
            {"name": "key", "kind": "label", "label": N_("Token"),
             "value": {"env": N_("present (from the environment)"),
                       "stored": N_("present (in Keychain)")}.get(
                 source or "", missing)},
        ]
    else:
        providers = runner.login_providers(resolved)
        signed = [p for p in providers if p["authenticated"]]
        options = [{"value": "", "label": N_("pick one")}] + [
            {"value": p["id"], "label": f"{p['name']} ✓" if p["authenticated"] else p["name"]}
            for p in providers]
        ui += [
            {"name": "login_provider", "kind": "choice", "label": N_("Provider"),
             "value": "", "options": options},
            {"name": "login", "kind": "button", "label": N_("Sign in")},
            {"name": "login_key", "kind": "secret", "label": N_("Key"),
             "value": "", "hint": N_("paste the key omp asks for")},
            {"name": "login_note", "kind": "label", "label": N_("Sign-in"),
             "value": (", ".join(str(p["id"]) for p in signed)
                       if signed else N_("no provider signed in"))},
        ]
    ui += [
        {"name": "check", "kind": "button", "label": N_("Check")},
        {"name": "checks", "kind": "log", "label": N_("Checks"), "value": ""},
    ]
    for control in ui:
        control["group"] = "settings"
    return ui


def _setting(name: str, value: object) -> tuple[str, str] | None:
    """The setting a control changes, or None when it is not one it takes."""
    setting = _SETTINGS.get(name)
    if setting is None or not isinstance(value, str):
        return None
    value = value.strip()
    if name == "type" and value not in runner.KNOWN:
        return None
    if name == "mode" and value not in MODES:
        return None
    if name == "auth" and value not in ("login", "key"):
        return None
    if name == "auth_env" and value and value not in keys.NAMES:
        return None
    if name == "cwd" and value and not Path(value).expanduser().is_dir():
        return None
    return setting, value


def _checks(settings: Settings) -> str:
    """What N_("Check") shows: one line per thing the runner needs."""
    return "\n".join(
        f"{'✓' if c['ok'] else '✗'} {c['name']}: {c['detail']}"
        for c in runner.health(
            str(settings.executor_binary or "").strip() or None,
            str(settings.executor_auth or "login"),
            str(settings.executor_auth_env or ""),
            str(settings.executor_model or ""),
        )["checks"])


def _card_body(request: dict) -> dict:
    """What the agent asked to show, as the door takes it."""
    title = str(request.get("title") or "").strip()[:200]
    say = str(request.get("say") or "").strip()[:400]
    url = str(request.get("url") or "").strip()
    if url:
        return {"kind": "link", "url": url, "title": title, "say": say}
    html = str(request.get("html") or "")
    if not html.strip():
        return {}
    return {"kind": "html", "html": html[:40_000], "title": title, "say": say}


# The modes as the card names them.
_MODE_LABELS = {"careful": N_("Careful — asks about every change"),
                "normal": N_("Normal — weighs itself whether to ask"),
                "auto": N_("Auto — asks nothing")}


def _taking(settings: Settings) -> bool:
    value = getattr(settings, "hands_taking", True)
    return True if value == "" else bool(value)


def _take_work(settings: Settings, value: object) -> bool:
    on = bool(value)
    settings.set("hands_taking", on)
    return on


def _mode(settings: Settings) -> str:
    mode = str(getattr(settings, "executor_mode", "") or "").strip()
    return mode if mode in MODES else MODE


def _when(item: dict) -> str:
    """When a piece of work was last touched, as a card shows it."""
    stamp = (item.get("time") or {}).get("updated") or 0
    if not stamp:
        return "?"
    return time.strftime("%d %b %H:%M", time.localtime(stamp / 1000))


def _session_lines(found: list[dict]) -> str:
    """The hands' work, newest first, as a person reads it on the card."""
    return "\n".join(
        f"{_when(item)} · {item.get('title') or _short(item.get('id') or '')}"
        for item in found)


def _recent_lines(found: list[dict]) -> str:
    """What the hands did lately, as a model reads it: title, when, and the
    id needed to go on with it."""
    lines = []
    for item in found:
        when = _when(item)
        title = str(item.get("title") or _short(item.get("id") or ""))
        lines.append(f"- {title} ({_short(item.get('id') or '')}, {when})")
    return "\n".join(lines)


INLINE_WAIT_S = 2.5

_CLI_SKILLS = [
    {
        "name": "code",
        "about": (
            "Run an autonomous coding task with the CLI agent (files, code, tests, git, "
            "multi-step work). Waits briefly; if longer, runs in background and reports."
        ),
        "effect": "change",
        "tier": "exec",
        "approval": "part",
        "within": 10.0,
        "params": {
            "type": "object",
            "required": ["task"],
            "properties": {
                "task": {"type": "string", "description": "Clear, complete task description."},
                "continues": {"type": "boolean", "description": "Continue the previous agent session."},
                "plan": {"type": "boolean", "description": "Plan only without editing files."},
                "mode": {
                    "type": "string",
                    "enum": ["steer", "followup", "interrupt"],
                    "description": (
                        "When a run is active: steer it (default), queue the task "
                        "for after it, or interrupt and replace it."
                    ),
                },
            },
        },
    },
    {
        "name": "review",
        "about": "Accept, reject, or rerun the changes of the last finished coding run.",
        "effect": "change",
        "tier": "write",
        "approval": "brain",
        "params": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": ["accept", "reject", "rerun"]},
                "run": {"type": "string", "description": "The run id from the changes card."},
            },
        },
    },
    {
        "name": "status",
        "about": "Check the current run: id, state, plan, and price.",
        "effect": "read",
        "tier": "read",
        "approval": "none",
        "params": {"type": "object", "properties": {}},
    },
    {
        "name": "wait",
        "about": "Wait for the current run to finish or stop, then report its state.",
        "effect": "read",
        "tier": "read",
        "approval": "none",
        "params": {
            "type": "object",
            "properties": {
                "timeout": {"type": "number", "description": "Seconds to wait; default 30."},
            },
        },
    },
    {
        "name": "steer",
        "about": "Tell the running task something without starting another.",
        "effect": "harmless",
        "tier": "exec",
        "approval": "part",
        "params": {
            "type": "object",
            "required": ["text"],
            "properties": {
                "text": {"type": "string", "description": "The instruction to add."},
                "instruction": {"type": "string", "description": "Alias for text."},
            },
        },
    },
    {
        "name": "followup",
        "about": "Queue a task to run after the current one finishes.",
        "effect": "harmless",
        "tier": "exec",
        "approval": "part",
        "params": {
            "type": "object",
            "required": ["task"],
            "properties": {
                "task": {"type": "string", "description": "The task to run next."},
            },
        },
    },
    {
        "name": "interrupt",
        "about": "Stop the current run without starting another.",
        "effect": "harmless",
        "tier": "exec",
        "approval": "part",
        "params": {"type": "object", "properties": {}},
    },
    {
        "name": "stop",
        "about": "Stop the currently running CLI agent task.",
        "effect": "harmless",
        "tier": "exec",
        "approval": "part",
        "params": {"type": "object", "properties": {}},
    },
    {
        "name": "recent",
        "about": "List recent CLI agent sessions in this workspace.",
        "effect": "read",
        "tier": "read",
        "approval": "none",
        "params": {"type": "object", "properties": {}},
    },
]


_TERMINAL = ("done", "failed", "partial", "stopped")


@dataclass
class _Run:
    """One piece of hands work, as the skills and the brain name it."""

    run_id: str
    task: str
    job: int = 0
    executor: str = "omp"
    state: str = "running"
    started: float = field(default_factory=time.monotonic)
    ended: float | None = None
    plan: list[dict] = field(default_factory=list)
    step: str = ""
    result: dict = field(default_factory=lambda: {
        "text": "", "files": [], "tests": [], "verified": False, "error": "",
    })
    usage: dict = field(default_factory=lambda: {"input": 0, "output": 0, "cost": 0.0})
    changes: list[dict] = field(default_factory=list)
    desk: object | None = None
    task_obj: asyncio.Task | None = None

    @property
    def terminal(self) -> bool:
        return self.state in _TERMINAL


class _Runs:
    """One active run at a time, and the words the skills use to control it."""

    def __init__(self, agent: Agent | None, *,
                 price: Callable[[], str] | None = None) -> None:
        self.agent = agent
        self.run: _Run | None = None
        self._price = price or (lambda: "")

    def begin(self, run: _Run, work: Awaitable[str]) -> _Run:
        """Make ``run`` the active one and do its work in the background."""
        self.run = run
        run.task_obj = asyncio.create_task(self._track(run, work), name=run.run_id)
        return run

    async def _track(self, run: _Run, work: Awaitable[str]) -> None:
        cancelled = False
        try:
            text = await work
        except asyncio.CancelledError:
            cancelled = True
            run.state = "stopped"
            run.result["text"] = run.result["text"] or "Stopped."
            raise
        except Exception as exc:  # noqa: BLE001 — the run's own failure is news
            run.state = "failed"
            run.result["error"] = str(exc)
            run.result["text"] = f"Failed: {exc}"
        else:
            if not run.terminal:
                stopped = (bool(getattr(run.desk, "stopped", False))
                           or (text or "").strip() == "Stopped.")
                run.state = "stopped" if stopped else "done"
            if text and not run.result["text"]:
                run.result["text"] = text
        finally:
            run.ended = run.ended or time.monotonic()
            if not cancelled:
                await self._after(run)

    async def _after(self, run: _Run) -> None:
        """Fill in what the run cost and what its plan came to."""
        if self.agent is None:
            return
        run.plan = await self.agent.todo()
        found = await self.agent.price()
        tokens = found.get("tokens") if isinstance(found, dict) else {}
        tokens = tokens if isinstance(tokens, dict) else {}
        run.usage = {
            "input": int(tokens.get("input") or 0),
            "output": int(tokens.get("output") or 0),
            "cost": float(found.get("cost") or 0.0) if isinstance(found, dict) else 0.0,
        }

    def active(self) -> _Run | None:
        run = self.run
        return run if run is not None and not run.terminal else None

    def status_text(self) -> str:
        run = self.run
        price = self._price() or "—"
        if run is None:
            return f"run: —\nstate: idle\nplan:\n(none)\nusage: {price}"
        return "\n".join([
            f"run: {run.run_id}",
            f"state: {run.state}",
            "plan:",
            _todo_lines(run.plan) or "(none)",
            f"usage: {price}",
        ])

    async def wait(self, timeout: float = 30.0) -> str:
        """Wait for the current run to end; a timeout returns it as it is."""
        run = self.run
        if run is None:
            return "Nothing is running."
        task = run.task_obj
        if task is not None and not task.done():
            await asyncio.wait({task}, timeout=max(0.0, timeout))
        return self.status_text()

    async def steer(self, text: str) -> str:
        run = self.active()
        if run is None or self.agent is None:
            return "Nothing is running."
        await self.agent.steer(text)
        run.step = text
        return f"Steered run {run.run_id}."

    async def followup(self, text: str) -> str:
        run = self.active()
        if run is None or self.agent is None:
            return "Nothing is running."
        await self.agent.follow_up(text)
        return f"Queued for after run {run.run_id}."

    async def interrupt(self) -> str:
        run = self.active()
        if run is None:
            return "No task is running."
        run_id = run.run_id
        await self._cancel(run)
        return f"Interrupted run {run_id}."

    async def stop(self) -> str:
        run = self.active()
        if run is None:
            return "No task is running."
        await self._cancel(run)
        return "Stopping active task."

    async def _cancel(self, run: _Run) -> None:
        if run.desk is not None:
            run.desk.stopped = True
        run.state = "stopped"
        task = run.task_obj
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def review(self, action: str, run_id: str = "") -> str:
        """Accept, reject, or point at the last finished run's changes."""
        run = self.run
        if run is None:
            return "No run to review."
        if run_id and run_id != run.run_id:
            return f"No run {run_id} to review."
        if not run.terminal:
            return f"Run {run.run_id} is still running."
        action = action.strip().lower()
        if action == "accept":
            run.result["review"] = "accepted"
            return f"Accepted run {run.run_id}."
        if action == "reject":
            if not run.changes:
                return f"Run {run.run_id} has no changes to reject."
            if self.agent is None:
                return "Failed: no agent folder to undo."
            ok, why = await _revert(self.agent.cwd, run.changes)
            if not ok:
                return f"Failed: {why}"
            count = len(run.changes)
            run.changes = []
            run.result["files"] = []
            run.result["review"] = "rejected"
            run.result["verified"] = False
            return f"Rejected run {run.run_id}: reverted {count} file(s)."
        if action == "rerun":
            return (
                f"To rerun run {run.run_id}, call the code skill with its task: "
                f"{run.task[:200]}"
            )
        return f"Unknown review action: {action or '(none)'}."

    async def code(self, task: str, *, mode: str = "steer") -> str | None:
        """``code`` while a run is active: steer, queue, or interrupt.

        None means the caller should start a run: nothing was active, or the
        interrupt stopped the old one and the new task is next.
        """
        if self.active() is None:
            return None
        if mode == "followup":
            return await self.followup(task)
        if mode == "interrupt":
            # abort_and_prompt acknowledges the replacement but the old run
            # has already ended; starting from a clean run is the only way
            # to report the new task's result honestly.
            await self._cancel(self.active())
            return None
        return await self.steer(task)


class _SkillDesk:
    """Desk adapter for an autonomous CLI skill run over /api/skills/*."""

    def __init__(self, wire: part.Wire, job_id: int, request: str,
                 on_step, on_permit, *, run_id: str = "",
                 plan: Callable[[], str] | None = None,
                 on_state: Callable[[str], None] | None = None) -> None:
        self._wire = wire
        self._job_id = job_id
        self._run_id = run_id
        self._plan = plan
        self._on_state = on_state
        self.asked = request
        self.follows = False
        self.stopped = False
        self._on_step = on_step
        self._on_permit = on_permit

    def step(self, text: str) -> None:
        self._on_step(text)
        if self._job_id:
            asyncio.create_task(self._post_step(text))

    async def _post_step(self, text: str) -> None:
        try:
            await self._wire.post("/api/skills/report", {
                "job": self._job_id, "run": self._run_id,
                "status": "running", "request": self.asked,
                "step": text, "plan": self._plan() if self._plan else "",
            })
        except Exception:  # noqa: BLE001 — progress step is best-effort
            pass

    async def permit(self, what: str, kind: str = "change", detail: str = "") -> bool:
        if self._on_state is not None:
            self._on_state("waiting_approval")
        try:
            answer = await self._wire.post("/api/skills/permit", {
                "job": self._job_id, "what": what, "kind": kind, "detail": detail[:4000],
            }, timeout=None)
        finally:
            if self._on_state is not None:
                self._on_state("running")
        if answer.status_code != 200:
            return False
        data = answer.json()
        allowed = bool(data.get("allow"))
        self._on_permit(
            what, allowed, str(data.get("by") or "person"),
            str(data.get("why") or ""),
        )
        return allowed

    async def ask(self, question: str) -> str:
        answer = await self._wire.post("/api/skills/ask", {
            "job": self._job_id, "question": question,
        }, timeout=None)
        if answer.status_code != 200:
            return ""
        return str(answer.json().get("answer") or "")


async def _verify(cwd: Path, command: str, limit: float = 300.0) -> tuple[list[dict], bool, str]:
    """Run the project's own check; its exit and tail are the run's evidence."""
    try:
        process = await asyncio.create_subprocess_shell(
            command, cwd=str(cwd), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as exc:
        return [{"command": command, "exit": -1, "tail": str(exc)}], False, str(exc)
    try:
        said, _ = await asyncio.wait_for(process.communicate(), limit)
    except TimeoutError:
        process.kill()
        said, _ = await process.communicate()
        tail = said.decode("utf-8", "replace")[-2000:]
        return ([{"command": command, "exit": -1,
                  "tail": f"timed out after {int(limit)} s"}],
                False, tail)
    code = int(process.returncode if process.returncode is not None else -1)
    tail = said.decode("utf-8", "replace")[-2000:]
    return [{"command": command, "exit": code, "tail": tail}], code == 0, tail


async def _revert(cwd: Path, found: list[dict]) -> tuple[bool, str]:
    """Undo exactly the patches the run showed; refuse if git cannot."""
    patch = "".join(str(item.get("patch") or "") for item in found)
    if not patch.strip():
        return False, "there is no patch to undo."
    try:
        process = await asyncio.create_subprocess_exec(
            "git", "apply", "-R", "--whitespace=nowarn", "-",
            cwd=str(cwd), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as exc:
        return False, str(exc)
    said, _ = await process.communicate(patch.encode("utf-8"))
    if process.returncode != 0:
        return False, said.decode("utf-8", "replace")[-1000:] or "git apply failed."
    return True, ""


async def _taken_changes(
    agent: Agent, show, *, review: dict | None = None
) -> tuple[list[dict], str]:
    """What the task changed, and one sentence to say about it."""
    found = await agent.changes()
    if not found:
        return [], ""
    try:
        await show(changes.card(found, review=review))
    except Exception:  # noqa: BLE001 — a card is a nicety, not the work
        logger.warning("the changes card was not shown")
    return found, changes.said(found, review=review is not None)


async def _shown_changes(agent: Agent, show) -> str:
    """What the task changed: a card in the chat, and one sentence to say."""
    return (await _taken_changes(agent, show))[1]


def _agent(settings: Settings, tap, show) -> Agent | None:
    kind = str(settings.executor or "omp").strip()
    entry = runner.KNOWN.get(kind)
    if entry is None:
        print(_("unknown agent {kind}").format(kind=kind), file=sys.stderr)
        return None

    setting = str(settings.executor_binary or "").strip()
    resolved = runner.resolve(setting or entry["binary"])
    if resolved is None:
        print(_("no agent {kind}: {binary} not found — set the path in the settings").format(
            kind=kind, binary=setting or entry["binary"]), file=sys.stderr)
        return None

    command = [resolved] + list(entry["command"][1:])
    known = next((k for k in AGENTS if k.name == kind), None)
    if known is None:
        print(_("agent {kind} is not in the table").format(kind=kind), file=sys.stderr)
        return None
    # The agent runs in its own home, so the person's shell is no help: the
    # sign-in or the one key it may use has to be carried in from here, or
    # omp starts with no model and dies. (5 December: it died that way —
    # "No default model selected" — because only the login path was built.)
    env = runner.agent_env(
        runner.agent_home(),
        runner.env(str(settings.executor_auth or "login"),
                   str(settings.executor_auth_env or ""),
                   str(settings.executor_model or "")),
    )
    return Agent(
        known,
        cwd=Path(str(settings.executor_cwd)).expanduser() if settings.executor_cwd else None,
        command=command,
        model=str(settings.executor_model or "").strip() or None,
        env=env,
        tap=tap,
        show=show,
        mode=_mode(settings),
    )


def _sweep(folder: Path) -> None:
    """Sockets left by hands that were killed rather than let go: a hands'
    socket is removed on the way out, and a kill gives it none."""
    for path in folder.glob("hands-*.sock"):
        try:
            pid = int(path.stem.removeprefix("hands-"))
            os.kill(pid, 0)
        except ValueError:
            continue
        except ProcessLookupError:
            path.unlink(missing_ok=True)
        except PermissionError:
            continue


async def run(settings: Settings | None = None, host: str | None = None) -> int:
    settings = settings or Settings()
    host = host or machine_host()
    session_file = Path(settings.parts_file).parent / "agent-session.json"
    try:
        resume = session_file.read_text(encoding="utf-8").strip()
    except OSError:
        resume = ""

    api: collections.deque[str] = collections.deque(maxlen=40)
    screen = Terminal()
    usage = {"cost": 0.0, "used": 0, "size": 0}
    told = 0

    def tap(direction: str, message: dict) -> None:
        nonlocal told
        if direction == "in":
            written = screen.written
            screen.feed(message)
            if screen.written != written:
                told += 1
        line = _line(direction, message)
        if line:
            api.append(line)
            told += 1

    folder = Path(settings.parts_file).parent
    _sweep(folder)
    held: dict = {}

    async def show(body: dict) -> dict:
        wire = held.get("wire")
        if wire is None:
            raise RuntimeError("not connected")
        answer = await wire.post("/api/skills/show", body, timeout=SHOW_S)
        if answer.status_code != 200:
            raise RuntimeError(answer.text[:200] or "the page did not take it")
        return answer.json()

    async def show_card(request: dict) -> str:
        """The agent's ``heare_show`` call, as the door takes it."""
        body = _card_body(request)
        if not body:
            return "Failed: nothing to show."
        try:
            await show(body)
        except Exception as exc:  # noqa: BLE001
            logger.warning("the card was not shown: %r", exc)
            return f"Failed: {exc}"
        return "Shown."

    agent = _agent(settings, tap, show_card)
    # Hands without an agent still knock: their settings are the only place
    # a wrong path can be put right, and they take no work meanwhile.
    name = agent.name if agent is not None else _kind(settings)
    about = agent.about if agent is not None else N_("no agent found — see ⚙")
    forms: list[str] = []
    skills_list = _CLI_SKILLS if agent is not None else []
    recent = await agent.recent() if agent is not None else []
    ui = [
        {"name": "taking", "kind": "toggle", "label": N_("Take work"),
         "value": _taking(settings)},
        {"name": "mode", "kind": "choice", "label": N_("Mode"), "value": _mode(settings),
         "options": [{"value": m, "label": _MODE_LABELS[m]} for m in MODES]},
        {"name": "agent", "kind": "label", "label": N_("Agent"), "value": name},
        {"name": "work", "kind": "label", "label": N_("State"), "head": True,
         "value": N_("waiting") if agent is not None else N_("not ready")},
        {"name": "usage", "kind": "label", "label": N_("Price"), "value": "—"},
        {"name": "plan", "kind": "log", "label": N_("Plan"), "value": ""},
        {"name": "sessions", "kind": "log",
         "label": N_("Agent's sessions"), "value": ""},
        {"name": "terminal", "kind": "terminal", "label": N_("Terminal"), "value": ""},
        {"name": "api", "kind": "log", "label": "API", "value": "",
         "group": "settings"},
    ] + await asyncio.to_thread(_settings_ui, settings, recent)
    values = {c["name"]: c["value"] for c in ui if "value" in c}
    restart = asyncio.Event()

    async def refresh_price() -> None:
        found = await agent.price() if agent is not None else {}
        tokens = found.get("tokens") or {}
        usage["cost"] = float(found.get("cost") or 0.0)
        usage["used"] = sum(int(tokens.get(key) or 0)
                            for key in ("input", "output", "reasoning"))

    async def check() -> None:
        values["checks"] = await asyncio.to_thread(_checks, Settings())
        held["wire"].report(values)

    login_busy = asyncio.Event()
    login_busy.set()  # free until the first run

    async def do_login(provider: str) -> None:
        """Sign omp in to its own home for one provider, guided from here."""
        binary = runner.resolve(str(settings.executor_binary or "").strip()
                                or runner.KNOWN["omp"]["binary"])
        if binary is None:
            values["login_note"] = N_("no omp: set the path in the settings")
            held["wire"].report(values)
            return
        env = runner.agent_env(runner.agent_home(), runner.env("login", ""))
        command = [binary, "--mode", "rpc", "--no-session"]

        async def on_open(url: str, instructions: str) -> None:
            values["login_note"] = instructions or url
            held["wire"].report(values)
            if url:
                with contextlib.suppress(Exception):
                    webbrowser.open(url)

        def on_key(title: str, placeholder: str) -> None:
            values["login_note"] = title or N_("paste the key")
            values["login_key"] = ""
            held["wire"].report(values)

        # The key comes back through the `login_key` control; wait for it.
        key_waiter: asyncio.Future = asyncio.get_running_loop().create_future()
        held["login_key_waiter"] = key_waiter

        async def key_answer(title: str, placeholder: str) -> str:
            on_key(title, placeholder)
            return await key_waiter

        try:
            ok, detail = await omp.login(
                command, provider, env, on_open=on_open, on_key=key_answer)
            values["login_note"] = _("Signed in.") if ok else f"{_('Not signed in:')} {detail}"
        finally:
            held.pop("login_key_waiter", None)
            values["login_key"] = ""
            held["wire"].report(values)

    def on_event(event: dict) -> None:
        if event.get("kind") == "call":
            asyncio.create_task(_handle_call(event))
            return
        if event.get("kind") != "control" or "wire" not in held:
            return
        control, value = event.get("name"), event.get("value")
        if control == "taking":
            values["taking"] = _take_work(settings, value)
        elif control == "check":
            asyncio.create_task(check())
            return
        elif control == "login":
            provider = str(values.get("login_provider") or "").strip()
            if not provider:
                values["login_note"] = N_("pick a provider first")
                held["wire"].report(values)
                return
            values["login_note"] = N_("signing in…")
            held["wire"].report(values)
            asyncio.create_task(do_login(provider))
            return
        elif control == "login_provider":
            values["login_provider"] = str(value or "")
            held["wire"].report(values)
            return
        elif control == "login_key":
            waiter = held.get("login_key_waiter")
            if waiter is not None and not waiter.done():
                waiter.set_result(str(value or ""))
            return  # never echoed back into a report
        elif (change := _setting(str(control), value)) is not None:
            settings.set(*change)
            values[str(control)] = change[1]
            values["work"] = N_("will apply the settings once free")
            restart.set()
        else:
            return
        held["wire"].report(values)

    async def work(wire: part.Wire) -> int:
        nonlocal resume, told
        held["wire"] = wire
        wire.report(values)
        sent = 0
        runs = _Runs(agent, price=lambda: str(values.get("usage") or ""))

        async def refresh_card() -> None:
            nonlocal sent, told
            ticks = 0

            async def refresh_plan() -> None:
                found = await agent.todo() if agent is not None else []
                values["plan"] = _todo_lines(found)
                run = runs.active()
                if run is not None:
                    run.plan = found

            async def refresh_sessions() -> None:
                values["sessions"] = _session_lines(await agent.recent()) \
                    if agent is not None else ""

            while True:
                await asyncio.sleep(0.4)
                ticks += 1
                if ticks % 5 == 0 and str(values.get("work", "")).startswith("working"):
                    await refresh_plan()
                    told += 1
                if ticks % 10 == 0:
                    await refresh_sessions()
                    told += 1
                if told != sent:
                    sent = told
                    values["api"] = "\n".join(api)
                    values["terminal"] = screen.text()
                    values["usage"] = _price(**usage) or values["usage"]
                    wire.report(values)

        async def _finish_code(wire: part.Wire, run: _Run, chosen: str,
                               plan_only: bool) -> str:
            nonlocal resume, told
            status = "done"
            out = ""
            desk = run.desk
            try:
                result = await agent.run(run.task, desk, resume=chosen, plan=plan_only)
                found, said = await _taken_changes(
                    agent, show,
                    review={"part": wire.pid, "run": run.run_id, "task": run.task},
                )
                run.changes = found
                out = f"{result} {said}".strip() if said else result
                if result.strip() == "Stopped." or getattr(desk, "stopped", False):
                    status = "stopped"
            except asyncio.CancelledError:
                status = "stopped"
                out = "Stopped."
                await _shown_changes(agent, show)
                raise
            except Exception as exc:
                status = "failed"
                out = f"Failed: {exc}"
                await _shown_changes(agent, show)
            else:
                if status == "done":
                    check = str(getattr(settings, "verify_command", "") or "").strip()
                    if check:
                        cwd = Path(str(getattr(settings, "executor_cwd", "") or ".")).expanduser()
                        try:
                            tests, verified, evidence = await _verify(cwd, check)
                        except Exception as exc:  # noqa: BLE001 — a broken check is a failure
                            tests, verified, evidence = [], False, str(exc)
                        run.result["tests"] = tests
                        run.result["verified"] = verified
                        if not verified:
                            status = "failed"
                            out = f"{out}\nVerification failed: {evidence}".strip()
            finally:
                screen.end(status, out)
                run.state = status
                run.result["text"] = out
                run.result["error"] = out if status == "failed" else ""
                run.result["files"] = [item.get("file") for item in run.changes
                                       if item.get("file")]
                run.ended = time.monotonic()
                told += 1
                if agent is not None and agent.last_session:
                    resume = agent.last_session
                    try:
                        session_file.write_text(agent.last_session, encoding="utf-8")
                    except OSError:
                        pass
                if not restart.is_set():
                    values["work"] = N_("waiting")
                if agent is not None:
                    run.plan = await agent.todo()
                wire.report(values)
                asyncio.create_task(refresh_price())
                await asyncio.sleep(0)
                if run.job:
                    try:
                        await wire.post("/api/skills/report", {
                            "job": run.job, "run": run.run_id,
                            "request": run.task, "status": status,
                            "result": out, "plan": _todo_lines(run.plan),
                        })
                    except Exception:  # noqa: BLE001
                        pass
            return out

        held["_handle_call"] = None

        async def _handle_call(event: dict) -> None:
            wire = held.get("wire")
            if wire is None:
                return
            sname = str(event.get("name") or "")
            args = event.get("args") if isinstance(event.get("args"), dict) else {}
            ok, result = True, ""
            try:
                if agent is None:
                    ok, result = False, "Failed: no CLI agent is configured."
                elif sname == "status":
                    result = runs.status_text()
                elif sname == "wait":
                    timeout = args.get("timeout")
                    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                        timeout = 30.0
                    result = await runs.wait(float(timeout))
                elif sname == "recent":
                    found = await agent.recent()
                    result = ("Recent work, newest first:\n" + _recent_lines(found)) if found else "No recent sessions."
                elif sname == "stop":
                    result = await runs.stop()
                elif sname == "interrupt":
                    result = await runs.interrupt()
                elif sname == "steer":
                    text = str(args.get("text") or args.get("instruction") or "").strip()
                    if not text:
                        ok, result = False, "Failed: empty instruction."
                    else:
                        result = await runs.steer(text)
                elif sname == "followup":
                    task_req = str(args.get("task") or "").strip()
                    if not task_req:
                        ok, result = False, "Failed: empty task."
                    else:
                        result = await runs.followup(task_req)
                elif sname == "review":
                    action = str(args.get("action") or "").strip().lower()
                    run_id = str(args.get("run") or "").strip()
                    if action not in ("accept", "reject", "rerun"):
                        ok, result = False, "Failed: action must be accept, reject, or rerun."
                    else:
                        result = await runs.review(action, run_id)
                elif sname == "code":
                    task_req = str(args.get("task") or "").strip()
                    mode = str(args.get("mode") or "steer").strip().lower()
                    if not task_req:
                        ok, result = False, "Failed: empty task."
                    elif (held_text := await runs.code(task_req, mode=mode)) is not None:
                        result = held_text
                    elif not values.get("taking"):
                        ok, result = False, "CLI hands are paused (Take work is off)."
                    else:
                        continues = args.get("continues") is True
                        plan_only = args.get("plan") is True
                        chosen = resume if (continues and resume) else (str(settings.executor_session or "").strip() if continues else "")
                        rep = await wire.post("/api/skills/report", {"request": task_req, "status": "running"})
                        job_id = int(rep.json().get("job") or 0) if rep.status_code == 200 else 0
                        run_id = f"run-{job_id}"
                        if job_id:
                            try:
                                await wire.post("/api/skills/report", {
                                    "job": job_id, "run": run_id,
                                    "request": task_req, "status": "running",
                                })
                            except Exception:  # noqa: BLE001 — the run goes on
                                pass
                        values["work"] = f"working: {task_req[:50]}"
                        wire.report(values)
                        screen.begin(task_req, new=not continues, asked=task_req)
                        run = _Run(run_id=run_id, task=task_req, job=job_id)

                        def on_state(state: str, run: _Run = run) -> None:
                            if not run.terminal:
                                run.state = state

                        run.desk = _SkillDesk(
                            wire, job_id, task_req,
                            on_step=lambda text: wire.report({**values, "work": f"working: {text[:45]}"}),
                            on_permit=screen.permit,
                            run_id=run_id,
                            plan=lambda: _todo_lines(run.plan),
                            on_state=on_state,
                        )
                        runs.begin(run, _finish_code(wire, run, chosen, plan_only))
                        try:
                            result = await asyncio.wait_for(
                                asyncio.shield(run.task_obj), INLINE_WAIT_S)
                            result = f"{result} (run {run_id})".strip()
                        except TimeoutError:
                            result = (
                                f"Running in background ({run_id}, job #{job_id}). "
                                "You can keep talking; I will report when it finishes."
                            )
                else:
                    ok, result = False, f"unknown skill: {sname}"
            except Exception as exc:
                ok, result = False, f"Failed: {exc}"
            await wire.post(f"/api/skills/{event['id']}", {"ok": ok, "result": result})

        held["_handle_call"] = _handle_call

        wiring = asyncio.create_task(refresh_card())
        try:
            await restart.wait()
            return RESTART
        finally:
            wiring.cancel()
            await asyncio.gather(wiring, return_exceptions=True)

    async def _handle_call(event: dict) -> None:
        fn = held.get("_handle_call")
        if fn is not None:
            await fn(event)

    try:
        return await part.live(
            {"channel": name, "forms": forms, "about": about,
             "key": f"{name}@{host}", "host": host, "skills": skills_list, "ui": ui},
            work, on_event=on_event, hello=_("hands: {name}").format(name=name),
            settings=settings)
    finally:
        if agent is not None:
            await agent.close()


def _agent_login() -> int:
    """Sign the agent in to its own omp home."""
    entry = runner.KNOWN["omp"]
    binary = runner.resolve(entry["binary"])
    if binary is None:
        print(_("no agent: {binary} not found").format(binary=entry["binary"]),
              file=sys.stderr)
        return 1
    env = runner.agent_env(runner.agent_home(), runner.env("login", ""))
    print(_("agent's home: {where}").format(where=runner.agent_home()))
    return subprocess.run([binary, "login"], env=env).returncode


def _store_key(name: str) -> int:
    """Keep a token for the agent on this machine, typed and never echoed."""
    if name not in keys.NAMES:
        print(_("no key {name}; known: {known}").format(
            name=name, known=", ".join(keys.NAMES)), file=sys.stderr)
        return 1
    value = getpass.getpass(_("{name} (not shown): ").format(name=name)).strip()
    if not value:
        print(_("nothing entered — not saved"), file=sys.stderr)
        return 1
    keys.store(name, value)
    print(_("{name} is saved on {host}. The hands take it when they start again: "
            "after any change in ⚙ or a restart.").format(
        name=name, host=socket.gethostname()))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="heare.cli_hands")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command")
    key = sub.add_parser("key", help=_("save the agent's token on this machine"))
    key.add_argument("name", choices=keys.NAMES)
    sub.add_parser("login", help=_("sign the agent in to its own home"))
    args = parser.parse_args()
    if args.command == "key":
        return _store_key(args.name)
    if args.command == "login":
        return _agent_login()
    logs.setup(args.verbose)
    layout.settle()
    try:
        while (code := asyncio.run(run())) == RESTART:
            logs.say(_("hands: new settings, starting again"))
        return code
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
