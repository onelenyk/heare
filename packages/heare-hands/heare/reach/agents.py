"""omp as the executor: one agent, whichever model it runs.

The assistant does not do the work. It knows who can, hands the task
over, shows what they are doing, asks the person before anything is
changed, and stops them when told to. The agent is omp: a process of its
own, spoken to over stdio RPC frames (``heare.reach.omp``).

Reading is free; a change is asked about. The question goes to the core
(``desk.permit``), which asks the person and catches the answer in code.
omp is started with ``--approval-mode write`` — every write tool asks —
and the answer is given back one act at a time.

The sessions omp saves are its own store, not a directory the hands can
list reliably, so the hands keep their own recent-work index beside the
agent's home; resume uses omp's own ``switch_session`` with the saved
session file.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from heare.reach import omp, runner
from heare.core import Desk
from heare.core.i18n import N_, _
from heare.reach.life import LifeOver, guarded

logger = logging.getLogger("heare.reach")

# How long an agent may say nothing before it is called stuck, and how long one
# task may run in total. A coder thinks for minutes, so idle is generous.
IDLE_S = 5 * 60.0
TOTAL_S = 30 * 60.0
# A process that cannot even say ready is not started; a stopped task gets
# this long to withdraw before its whole process group is killed.
START_S = 60.0
STOP_GRACE_S = 5.0
STOP_POLL_S = 0.2

# What an agent may do without asking: looking is not changing. omp's own
# write-mode already keeps read tools free; bash still asks for every
# command, so the looking commands below are read here and let through.
_READING_TOOLS = frozenset({"read", "grep", "glob", "list", "lsp",
                            "webfetch", "websearch", "search", "think", "fetch"})
_LOOKING = (
    "ls", "cat", "head", "tail", "wc", "pwd", "echo", "date", "which", "file",
    "stat", "tree", "find", "grep", "rg", "sort", "uniq", "cut", "du", "df",
    "ps", "uname", "whoami", "git status", "git log", "git diff", "git show",
    "git branch",
)

# A request, as a person would say it. An agent's own title is often
# just a path or a command line.
_DOING = {
    "edit": N_("change the file"), "delete": N_("delete"), "move": N_("move"),
    "execute": N_("run the command"),
}

# A command's setup is not the act: the person is owed the command, not the
# environment wrapped around it.
_SETUP = re.compile(r"^(?:export\s+)?(?:[A-Za-z_][A-Za-z0-9_]*=\S+(?:\s+|$))+")
# Said, not printed: the screen has the whole command.
_COMMAND_CHARS = 60

# How many recent sessions the hands remember for «Continue».
_RECENT_MAX = 20


def _command_said(command: str) -> str:
    """The act, without its setup, short enough to say aloud."""
    said = " ".join(_SETUP.sub("", command).split()) or " ".join(command.split())
    return said if len(said) <= _COMMAND_CHARS \
        else said[:_COMMAND_CHARS - 3] + "…"


def _where(raw: dict) -> str:
    """The path an action names, however this release of omp spells it."""
    for key in ("command", "path", "file_path", "filepath"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _what(request: dict) -> str:
    """What the agent wants to do, in words fit to be said aloud."""
    call = request.get("toolCall")
    call = call if isinstance(call, dict) else {}
    raw = call.get("rawInput")
    raw = raw if isinstance(raw, dict) else {}
    command = raw.get("command")
    target = str(command or _where(raw) or call.get("title") or "")
    if command:
        target = _command_said(str(target))
    elif "/" in target and " " not in target:
        target = Path(target).name  # the name is enough to say; the screen has the rest
    doing = _(_DOING.get(call.get("kind") or "", N_("do")))
    return f"{doing} {target}".strip()


@dataclass(frozen=True)
class Known:
    name: str
    binary: str
    command: tuple[str, ...]
    about: str


KNOWN: tuple[Known, ...] = tuple(
    Known(name, entry["binary"], tuple(entry["command"]), entry["label"])
    for name, entry in runner.KNOWN.items()
)


def installed() -> list[Known]:
    """The known agents this machine actually has."""
    by_name = {known.name: known for known in KNOWN}
    return [
        by_name[found["type"]]
        for found in runner.detect()
        if found["type"] in by_name
    ]


# The model is chosen per session; omp's own default is the person's choice.
MODEL = ""

# How much the agent does on its own (the owner's choice, 24 October):
# «careful» brings every change to the person; «normal» lets the judge in
# the brain weigh each one against what the person asked; «auto» asks about
# nothing. Every mode refuses an action that names an admin tool; the check
# is a literal word scan of the action, so an obfuscated command
# (`sh -c "$(printf su)do …"`) can slip past it — `auto` has no other gate.
MODES = ("careful", "normal", "auto")
MODE = "normal"

# Never, in any mode.
_NEVER = (
    "sudo", "su", "security", "defaults write", "defaults delete", "systemsetup",
    "networksetup", "pmset", "spctl", "csrutil", "nvram", "diskutil", "launchctl",
    "dscl", "passwd", "chsh", "fdesetup", "tccutil",
)
_NEVER_WORDS = frozenset(pattern.split()[0] for pattern in _NEVER)
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")


def _never(text: str) -> str | None:
    """The forbidden word an action names, if any, wherever it is spelled."""
    found = _NEVER_WORDS.intersection(_WORD.findall(text))
    return min(found) if found else None


# Told to the agent with every task: a rule it cannot see is a rule it
# walks into.
_RULES = {
    "careful": "",
    "normal": ("[heare rules] Delete files to the Trash: `trash <path>`, not `rm`. "
               "What cannot be undone or will be seen by others is weighed "
               "first and may be put to the owner.\n\n"),
    "auto": "[heare rules] When deleting files, use `trash <path>`, not `rm`.\n\n",
}

# Said with the first prompt of a session: a voice has no room for markdown,
# and a question is the one thing the agent cannot settle on its own.
VOICE_RULES = (
    "You answer by voice: your text will be read aloud. Speak briefly, in one "
    "or two sentences, as a person would, in the language of the request. No "
    "markdown, lists, tables or code. If you do something long, say at the end "
    "in one sentence what came of it. If the work needs the person's word — a "
    "path, a choice, a detail you do not know — call the `question` tool and "
    "wait for the answer; do not guess."
)


def _recent_path(home: Path) -> Path:
    return home / "recent.json"


def _read_recent(home: Path) -> list[dict]:
    try:
        data = json.loads(_recent_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _write_recent(home: Path, entries: list[dict]) -> None:
    try:
        _recent_path(home).write_text(json.dumps(entries, ensure_ascii=False),
                                      encoding="utf-8")
    except OSError:
        pass


class Agent:
    """omp in the form the core asks of an executor."""

    def __init__(self, known: Known, *, cwd: str | Path | None = None,
                 home: Path | None = None, command: list[str] | None = None,
                 env: dict[str, str] | None = None,
                 model: str | None = None,
                 tap: Callable[[str, dict], None] | None = None,
                 show: Callable[[dict], Any] | None = None,
                 mode: str = MODE) -> None:
        self.name = known.name
        self.id = self.name
        self.mode = mode if mode in MODES else MODE
        self.about = known.about
        self._known = known
        self._cwd = Path(cwd).expanduser() if cwd else Path.home() / "heare-work"
        self._home = home or Path.home() / ".heare"
        self._command = command or list(known.command)
        self._env = env
        self._model = model
        self._tap = tap
        self._show = show
        self._agent: omp.Agent | None = None
        self._session: omp.Session | None = None
        self._last = ""  # the saved session file of the last task
        self._told = False
        self._desks: dict[str, Desk] = {}
        self._refused: dict[str, list[str]] = {}
        self._waiting = 0
        self._activity = time.monotonic()
        self._starting = asyncio.Lock()

    async def _started(self) -> omp.Agent:
        """One process for every task, started when first needed — and a
        dead one is thrown away rather than reused."""
        async with self._starting:
            if self._agent is not None and not self._agent.alive:
                await self._agent.close()
                self._agent = None
            if self._agent is None:
                env = self._env
                if env is None:
                    env = runner.agent_env(
                        runner.agent_home(),
                        runner.env("login", ""))
                logs = self._home / "logs"
                logs.mkdir(parents=True, exist_ok=True)
                command = list(self._command)
                if self._model:
                    command += ["--model", self._model]
                agent = omp.Agent(
                    self.name, on_permission=self._decide, on_question=self._asked,
                    show=self._shown, cwd=self._cwd,
                    stderr=logs / f"agent-{self.name}.log",
                    command=command, env=env, tap=self._tap,
                )
                try:
                    await asyncio.wait_for(agent.start(), START_S)
                except BaseException:
                    await agent.close()
                    raise
                self._agent = agent
            return self._agent

    async def _shown(self, request: dict) -> str:
        """The agent's ``heare_show`` call, carried to the page as a card."""
        if self._show is None:
            return "Failed: nothing to show."
        try:
            return str(await self._show(request))
        except Exception as exc:  # noqa: BLE001 — a card is a nicety, not the work
            logger.warning("the card was not shown: %r", exc)
            return f"Failed: {exc}"

    async def _decide(self, session: omp.Session, request: dict) -> str:
        desk = self._desks.get(session.id)
        if desk is None:
            return "reject"
        call = request.get("toolCall") or {}
        if not isinstance(call, dict):
            call = {}
        what = _what(request)
        detail = json.dumps({k: call.get(k) for k in ("kind", "title", "rawInput")
                             if call.get(k)}, ensure_ascii=False)
        # The floor is checked before the mode: `auto` may skip the person,
        # but it may not hand out root, keychain or system settings.
        if _never(detail):
            self._refused.setdefault(session.id, []).append(what)
            return "reject"
        if self.mode == "auto":
            return "allow"
        kind = call.get("kind") or ""
        command = str((call.get("rawInput") or {}).get("command") or "")
        if kind in _READING_TOOLS or _looking_command(command):
            allowed = await desk.permit(what, "read", detail)
        elif self.mode == "normal":
            allowed = await desk.permit(what, "judge", detail)
        else:
            allowed = await desk.permit(what, "change", detail)
        if not allowed:
            self._refused.setdefault(session.id, []).append(what)
        return "allow" if allowed else "reject"

    async def _asked(self, session: omp.Session, question: str) -> str:
        """The agent's own question, carried to the person and answered."""
        desk = self._desks.get(session.id)
        ask = getattr(desk, "ask", None)
        if ask is None:
            return ""
        self._waiting += 1
        try:
            return await ask(question)
        finally:
            self._waiting -= 1
            self._activity = time.monotonic()

    @property
    def cwd(self) -> Path:
        return self._cwd

    @property
    def last_session(self) -> str:
        return self._last

    async def changes(self) -> list[dict]:
        """What the last task changed in the working folder, from git."""
        return await asyncio.to_thread(_git_changes, self._cwd)

    async def recent(self) -> list[dict]:
        """What the hands did lately, newest first: the hands' own index."""
        return _read_recent(self._home)[:_RECENT_MAX]

    async def branch(self, session_file: str = "") -> bool:
        """Go on in a branch of a session: the original stays as it was."""
        agent = await self._started()
        try:
            session = await agent.open_session(session_file or self._last)
            branch = await session.fork()
        except omp.OmpError:
            return False
        self._session, self._last = branch, branch.id
        return True

    async def todo(self) -> list[dict]:
        """The agent's own plan for the session it is in, as it stands now."""
        if self._session is None:
            return []
        try:
            return await self._session.todo()
        except omp.OmpError:
            return []

    def _conversation(self) -> omp.Session:
        if self._session is None:
            raise omp.OmpError(f"{self.name}: no running session")
        return self._session

    async def steer(self, text: str) -> None:
        """Say something into the turn that is running."""
        await self._conversation().steer(text)

    async def follow_up(self, text: str) -> None:
        """Give the agent the next piece of work once this turn yields."""
        await self._conversation().follow_up(text)

    async def abort_and_prompt(self, text: str) -> None:
        """Interrupt the turn and start one with ``text``."""
        await self._conversation().abort_and_prompt(text)

    async def price(self) -> dict:
        """What the last task cost: omp keeps the bill per session."""
        if self._agent is None or self._session is None:
            return {}
        try:
            found = await self._agent.stats()
        except omp.OmpError:
            return {}
        return found if isinstance(found, dict) else {}

    async def run(self, task: str, desk: Desk, *, resume: str = "",
                  plan: bool = False) -> str:
        """Do the task. ``plan`` runs this turn as the agent that only looks:
        a plan, no changes, and the person's word decides what happens next."""
        agent = await self._started()

        def on_event(event: omp.Event) -> None:
            self._activity = time.monotonic()
            if event.kind in ("tool", "tool_done") and event.text:
                desk.step(event.text[:80])

        session = await (agent.open_session(resume, on_event)
                         if resume else agent.session(on_event))
        self._session = session
        self._desks[session.id] = desk
        self._activity = time.monotonic()
        told = bool(resume) or self._told
        prompt_text = ("" if told else VOICE_RULES + "\n\n") + _RULES[self.mode] + task
        if plan:
            prompt_text = (
                "Plan only: look, decide what to do, and say the plan. "
                "Change nothing and run nothing that changes.\n\n" + prompt_text
            )
        prompt = asyncio.create_task(
            session.prompt(prompt_text), name=f"turn-{session.id[:8]}")
        watch = asyncio.create_task(
            self._called_off(desk, session, agent, prompt),
            name=f"stop-{session.id[:8]}")
        try:
            await guarded(prompt,
                          lambda: time.monotonic() if self._waiting else self._activity,
                          idle_s=IDLE_S, total_s=TOTAL_S, stop=session.cancel)
        except asyncio.CancelledError:
            try:
                await asyncio.shield(session.cancel())
            except Exception:  # noqa: BLE001
                logger.exception("%s: could not be told to stop", self.name)
            raise
        except LifeOver:
            await self._retire(agent)
            raise
        except omp.OmpError:
            if not getattr(desk, "stopped", False):
                raise
        finally:
            self._told = True
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
            self._desks.pop(session.id, None)
            refused = self._refused.pop(session.id, [])
        if session.status == "cancelled" or getattr(desk, "stopped", False):
            return "Stopped."
        await self._remember(session)
        said = session.answer or session.text
        said = said.rpartition("</think>")[2].strip() if "</think>" in said else said.strip()
        if refused:
            return (f"NOT done: the person just said «no» to: "
                    f"{'; '.join(refused)}. {said}").strip()
        return said or "The agent finished and said nothing; whether it was done is unknown."

    async def _remember(self, session: omp.Session) -> None:
        """Keep the session file for «continue» and the recent-work index."""
        try:
            state = await self._agent.state()
        except omp.OmpError:
            state = {}
        session_file = str(state.get("sessionFile") or "")
        if session_file:
            self._last = session_file
        entries = _read_recent(self._home)
        entries = [e for e in entries if e.get("id") != session_file]
        entries.insert(0, {
            "id": session_file,
            "title": str(state.get("title") or ""),
            "time": {"updated": int(time.time() * 1000)},
        })
        _write_recent(self._home, entries[:_RECENT_MAX])

    async def _called_off(self, desk: Desk, session: omp.Session,
                          agent: omp.Agent, prompt: asyncio.Task) -> None:
        """Watch for «стоп» between events; a task that will not withdraw
        is not left running after the person has called it off."""
        while not prompt.done():
            await asyncio.sleep(STOP_POLL_S)
            if not getattr(desk, "stopped", False):
                continue
            try:
                await session.cancel()
            except Exception:  # noqa: BLE001 — a dead process is already stopped
                logger.exception("%s: could not be told to stop", self.name)
            try:
                await asyncio.wait_for(asyncio.shield(prompt), STOP_GRACE_S)
            except TimeoutError:
                await self._retire(agent)
            except Exception:  # noqa: BLE001 — the turn ended on its own
                pass
            return

    async def _retire(self, agent: omp.Agent) -> None:
        if self._agent is agent:
            self._agent = None
        await agent.close()

    async def close(self) -> None:
        if self._agent is not None:
            await self._agent.close()
            self._agent = None


def _looking_command(command: str) -> bool:
    """A command that only looks: never worth a question, nor a judge."""
    if not command:
        return False
    return any(command == name or command.startswith(name + " ")
               for name in _LOOKING)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:

    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, text=True, timeout=10,
    )


def _git_changes(cwd: Path) -> list[dict]:
    """What git says changed in the working folder: one entry per file.

    A person sees staged and unstaged edits in one diff, and new files are
    part of the work even before ``git add``. Reading only unstaged tracked
    files hid both, which made «what changed» wrong exactly when it mattered.
    A folder that is not a repository has no diff to tell.
    """

    try:
        inside = _git(cwd, "rev-parse", "--is-inside-work-tree")
        if inside.returncode != 0:
            return []

        files: dict[str, dict] = {}

        def collect(stat_args: tuple[str, ...], patch_args: tuple[str, ...]) -> None:
            stat = _git(cwd, *stat_args)
            if stat.returncode != 0:
                return
            for line in stat.stdout.splitlines():
                added, removed, path = (line.split("\t") + ["", "", ""])[:3]
                if not path:
                    continue
                patch = _git(cwd, *patch_args, "--", path).stdout
                found = files.setdefault(path, {
                    "file": path, "additions": 0, "deletions": 0, "patch": "",
                })
                found["additions"] += int(added) if added.isdigit() else 0
                found["deletions"] += int(removed) if removed.isdigit() else 0
                found["patch"] += patch

        collect(("diff", "--numstat", "--", ":/"),
                ("diff", "--"))
        collect(("diff", "--cached", "--numstat", "--", ":/"),
                ("diff", "--cached", "--"))

        untracked = _git(cwd, "ls-files", "--others", "--exclude-standard", "--", ":/")
        if untracked.returncode == 0:
            for path in untracked.stdout.splitlines():
                if not path:
                    continue
                num = _git(cwd, "diff", "--no-index", "--numstat", "--", "/dev/null", path)
                added = 0
                if num.stdout:
                    first = (num.stdout.splitlines()[0].split("\t") + [""])[0]
                    added = int(first) if first.isdigit() else 0
                patch = _git(cwd, "diff", "--no-index", "--", "/dev/null", path).stdout
                files[path] = {
                    "file": path, "additions": added, "deletions": 0, "patch": patch,
                }

        return list(files.values())
    except (OSError, subprocess.SubprocessError):
        return []


def connect(settings: Any) -> list[Agent]:
    """The agent the settings name (``executor``), working in its own folder."""
    only = str(getattr(settings, "executor", "") or "").strip().lower()
    cwd = Path(getattr(settings, "executor_cwd", "")
               or Path.home() / "heare-work").expanduser()
    cwd.mkdir(parents=True, exist_ok=True)
    found = [k for k in installed() if only in ("", "all") or k.name == only]
    return [Agent(k, cwd=cwd) for k in found]
