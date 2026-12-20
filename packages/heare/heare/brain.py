"""The brain: model, memory, delegator, executors, engine — and itself.

Runs on its own, with no body:

    uv run python -m heare.brain

A body is not part of it. The brain opens its door — the API in ``api/`` —
and a body connects to that door. That is how a person speaks to the brain
and hears it back; the brain itself has no ears and no mouth.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any

from heare import layout, logs
from heare import lifeline
from heare.core import i18n
from heare.core.i18n import _
from heare.reactive.agent.prompt import persona
from heare.reactive.tools.ports import Bodies
from heare.api import backup
from heare.api import notify
from heare.api import pair as codes
from heare.config import HOME, Settings
from heare.core import Core, Message
from heare.jobs import Job, JobScheduler, JobStore
from heare.features import Features
from heare.reactive.agent.language import for_language
from heare.mind import Mind

logger = logging.getLogger("heare.brain")


def voice_hears(out: object) -> bool:
    """Whether saying through *out* would actually reach the room.

    A body reports its own switches (`speaker`), and a muted speaker is
    silence even though ``say`` returns happily. Nothing reported yet means
    audible: the reply is the common case and the tool must not refuse it.
    """
    values = getattr(out, "values", None) or {}
    return values.get("speaker") is not False


class _PluginShow:
    def __init__(self, show: Any) -> None:
        self._show = show

    async def show(self, arguments: dict[str, Any]) -> str:
        return await self._show(arguments)


class _PluginSkills:
    def __init__(self, root: Path) -> None:
        self._root = root

    async def run(self, arguments: dict[str, Any]) -> str:
        from heare.reactive.tools import skills

        return await skills.run(self._root, arguments)


class _PluginChat:
    """The chat surface exposed to plugin tools through ``k.service("chat")``."""

    def __init__(self, state: Any, record_said: Any, speak_aloud: Any) -> None:
        self._state = state
        self._record_said = record_said
        self._speak_aloud = speak_aloud

    def emit_said(self, text: str, channel: str = "chat") -> None:
        self._state.emit("said", text=text, channel=channel)

    async def record_said(self, text: str, channel: str = "chat") -> None:
        await self._record_said(text, channel)

    async def speak_aloud(self, text: str) -> str:
        return await self._speak_aloud(text)


DETAIL_LIMIT = 4000


def _clip_detail(said: str) -> str:
    return said[:DETAIL_LIMIT] + ("…" if len(said) > DETAIL_LIMIT else "")


def _gate_detail(name: str, args: dict[str, Any]) -> str:
    """The one thing the person is allowing, in their own words: the command or path."""
    for key in ("command", "check", "path", "patch", "content", "task", "text"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return " · " + _clip_detail(" ".join(value.split()))
    if args:
        return " · " + _clip_detail(str(args))
    return ""


def _gate_tier(name: str, args: dict[str, Any]) -> str:
    """The kind of call when the tool itself did not say: a command is exec,
    anything else that changes the machine is a write."""
    if str(args.get("command") or args.get("check") or "").strip():
        return "exec"
    return "write"


def _plain_speech(text: str) -> str:
    """Strip markdown formatting so TTS reads clean prose instead of symbols."""
    cleaned = re.sub(r"```[^\n]*\n([\s\S]*?)```", r"\1", text)
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    cleaned = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"^\s{0,3}(?:[-*_]\s*){3,}$", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"^\s{0,3}#{1,6}\s+", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"^\s{0,3}>\s?", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"^\s*[-*+]\s+", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"\*\*([^*]+)\*\*|__([^_]+)__", lambda m: m.group(1) or m.group(2), cleaned)
    cleaned = re.sub(r"~~([^~]+)~~", r"\1", cleaned)
    cleaned = re.sub(r"\*([^*\n]+)\*", r"\1", cleaned)
    cleaned = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"\1", cleaned)
    return " ".join(cleaned.split())


def model_info(settings: Settings) -> dict:
    """Which model is answering — and whether it is the one that was chosen.

    A chosen provider with no key falls back to another, and that has to be
    visible: the old dashboard showed a choice that changed nothing.
    """
    from heare.reactive.agent.llm import resolve_llm
    from heare.providers import PROVIDERS

    wanted = str(settings.llm_provider or "deepseek").lower()
    logging.getLogger("heare.reactive.agent.llm").disabled = True
    try:
        cfg = resolve_llm(settings)
    except RuntimeError as exc:
        return {"wanted": wanted, "error": str(exc),
                "name": persona.name(settings.identity_file)}
    finally:
        logging.getLogger("heare.reactive.agent.llm").disabled = False
    return {
        "provider": cfg.provider, "model": cfg.model, "wanted": wanted,
        "fallback": cfg.provider != wanted, "providers": sorted(PROVIDERS),
        "name": persona.name(settings.identity_file),
    }


_SKILL_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def _strip_frontmatter(raw: str) -> str:
    text = raw.lstrip("\ufeff")
    if not text.startswith("---\n"):
        return text.strip()
    end = text.find("\n---\n", 4)
    if end == -1:
        return text.strip()
    return text[end + 5 :].strip()


def _read_skill_body(root: Path, cmd: str) -> tuple[str, str] | None:
    if not root.is_dir():
        return None
    parts = [p.strip().lower() for p in cmd.split("/")]
    if len(parts) == 1 and _SKILL_SLUG_RE.match(parts[0]):
        slug = parts[0]
        direct = root / slug / "SKILL.md"
        candidates = [direct] if direct.is_file() else sorted(root.glob(f"*/{slug}/SKILL.md"))
        label = slug
    elif len(parts) == 2 and all(_SKILL_SLUG_RE.match(p) for p in parts):
        candidates = [root / parts[0] / parts[1] / "SKILL.md"]
        label = f"{parts[0]}/{parts[1]}"
    else:
        return None
    for candidate in candidates:
        if candidate.is_file():
            try:
                body = _strip_frontmatter(candidate.read_text(encoding="utf-8"))
            except (OSError, UnicodeError):
                return None
            return (label, body) if body else None
    return None


class _PluginApprover:
    """Route plugin kernel effects through the same policy as model tools."""

    def __init__(self, brain: "Brain") -> None:
        self._brain = brain

    async def allow(self, request: Any) -> bool:
        return await self._brain._allow_plugin(request)


class Brain:
    """Everything that thinks, and runs on its own."""

    def __init__(self, settings: Settings | None = None) -> None:
        from heare.memory.book import Book
        from heare.memory.facts import SQLiteFacts
        from heare.memory.journal import Journal

        self.settings = settings or Settings()
        persona.ensure(self.settings.identity_file)
        names = persona.names(self.settings.identity_file)
        self.journal = Journal(self.settings.events_dir)
        self.facts = SQLiteFacts(self.settings.db_path)
        self._job_store = JobStore(
            Path(self.settings.memory_dir).parent / "jobs.json",
            on_change=lambda: (
                self.core.state.emit("feature", id="jobs", state="changed")
                if hasattr(self, "core")
                else None
            ),
        )
        self.memory = Book(
            self.settings.db_path, names=sorted(names),
            profile_dir=self.settings.memory_dir, journal=self.journal,
            facts=self.facts,
        )
        self.mind = Mind(
            self.facts, self._job_store, self.settings,
            journal=self.journal, memory=self.memory,
        )
        # What is said to the person follows the language chosen on the page.
        i18n.choose(lambda: str(self.settings.language))
        # The door owns the registry and hands its reader over when it opens.
        self.bodies: Bodies | None = None
        self._skills_dir = Path(self.settings.memory_dir).parent / "skills"

        self._build_reactive_loop(names)
        self._attach_reactive_tools()

        self.features = Features(self.core.state.emit)
        self._runner: Any = None

    def _expand_slash_command(self, message: Message) -> Message:
        """Expand ``/learn`` or ``/<skill-name>`` slash commands into prompt instructions."""
        stripped = (message.text or "").lstrip()
        if not message.person or not stripped.startswith("/"):
            return message
        parts = stripped[1:].split(None, 1)
        if not parts:
            return message
        cmd = parts[0].strip()
        args = parts[1].strip() if len(parts) > 1 else ""
        if cmd.lower() == "learn":
            focus = f" about: {args}" if args else " from this conversation"
            expanded = (
                "[slash command /learn]\n"
                f"Review the recent workflow, error recoveries, or corrections{focus}, "
                "and save or patch a reusable local skill via the `skills` tool "
                "(preferring `patch` if a matching skill already exists). "
                "Briefly confirm what you saved or updated."
            )
            return replace(message, text=expanded)
        found = _read_skill_body(self._skills_dir, cmd)
        if found is None:
            return message
        label, body = found
        expanded = f"[skill: {label}]\n{body}\n[/skill]"
        if args:
            expanded += f"\n\n{args}"
        return replace(message, text=expanded)

    async def _stop_runs(self) -> int:
        """«Стоп» reaches delegated tasks."""
        return await self._delegator.stop_all()

    def _run_store(self) -> Any:
        """One run journal per brain; the first look fails runs a dead brain left."""
        import sqlite3

        from heare.reactive.agent.run_store import RunStore

        store = getattr(self, "_runs", None)
        if store is None:
            store = RunStore(
                Path(self.settings.memory_dir) / "runs.sqlite",
                notify=lambda: self.core.state.emit("feature", id="runs", state="changed"),
            )
            try:
                store.recover()
            except (OSError, sqlite3.Error):
                logger.exception("could not recover stale runs")
            self._runs = store
        return store

    def _build_reactive_loop(self, names: set[str]) -> None:
        """Loop 1 (foreground): conversation, LLM graph, prompt, and delegation."""
        from heare.reactive.agent.chat import Chat
        from heare.reactive.agent.judge import Judge
        from heare.reactive.tools import skills as skills_tool
        from heare.reactive.tools.skills import render_index

        async def _approval_gate(name: str, args: dict[str, Any]) -> tuple[bool, str]:
            if str(getattr(self.settings, "executor_mode", "") or "").strip() == "auto":
                return True, ""
            toolbox = getattr(self, "_toolbox", None)
            tier = ""
            tier_of = getattr(toolbox, "tier", None)
            if callable(tier_of):
                tier = tier_of(name)
            if not tier:
                tier = _gate_tier(name, args)
            detail = _gate_detail(name, args).removeprefix(" · ") or _("(no arguments)")
            core = getattr(self, "core", None)
            if core is None:
                return False, _("Allow {tier} {name}{detail}?").format(
                    tier=tier, name=name, detail=detail)
            return await core.ask_action(name, detail, tier)

        chat_kwargs: dict[str, Any] = {
            "checkpoint_db": Path(self.settings.memory_dir) / "graph_checkpoints.sqlite",
            "on_verb": lambda name, args, call_id: self.core.state.emit(
                "verb", name=name, arguments=args, id=call_id),
            "on_verb_result": lambda name, args, ok, ms, result, call_id: self.core.state.emit(
                "verb_result", name=name, arguments=args, ok=ok, ms=ms, result=result,
                id=call_id),
            "approval_gate": _approval_gate,
            "review_context_factory": skills_tool.background_review_context,
        }
        self._chat = Chat(self.settings, **chat_kwargs)

        async def _build_prompt() -> str:
            base = await persona.prompt(
                self.core.state.around, self.bodies.parts() if self.bodies else None,
                identity=self.settings.identity_file,
                hands=bool(
                    self.core.state.tasks or (self.bodies and self.bodies.skilled())
                ),
                plugins_dir=Path(__file__).resolve().parent / "plugins",
            )
            extras: list[str] = []
            index = render_index(self._skills_dir, max_chars=1500)
            if index:
                extras.append(f"[local skills]\n{index}\n[/local skills]")
            if extras:
                return f"{base}\n\n" + "\n\n".join(extras)
            return base

        self.core = Core(
            self._chat,
            memory=self.memory,
            gate=Judge(self.settings),
            prompt=_build_prompt,
            names=names, judge=lambda: persona.JUDGE,
            words=lambda: for_language(self.settings.language),
        )
        orig_hear = self.core.hear

        def _hear(message: Message) -> None:
            orig_hear(self._expand_slash_command(message))

        setattr(self.core, "hear", _hear)
        self.core.stop_runs = self._stop_runs

    def _attach_reactive_tools(self) -> None:
        from heare.reactive.agent.delegate import Delegator
        from heare.reactive.tools import Toolbox

        async def _record_said(text: str, channel: str) -> None:
            self.core.history.append({"role": "assistant", "content": text})
            await self.memory.keep("assistant", text, channel)

        async def _speak_aloud(text: str) -> str:
            out = self.core.outputs.get("voice")
            if out is not None and not voice_hears(out):
                return ("The speaker is muted, so nothing was heard. Say it in chat "
                        "instead, or ask the person to turn the sound back on.")
            if out is not None:
                async def _one():
                    yield text

                self.core.state.set_phase("speaking")
                await out.say(_one())
                self.core.state.emit(
                    "said",
                    text=text,
                    channel="voice",
                    failed=None,
                    seconds=0.0,
                    first=0.0,
                    calls=0,
                    looked=0,
                )
                await _record_said(text, "voice")
                return "Spoken aloud."
            self.core.state.emit(
                "said",
                text=text,
                channel="voice",
                speak=True,
                failed=None,
                seconds=0.0,
                first=0.0,
                calls=0,
                looked=0,
            )
            await _record_said(text, "voice")
            return "Spoken aloud (web)."

        async def _show_on_page(arguments: dict[str, Any]) -> str:
            page = self.core.outputs.get("page")
            if page is None or not hasattr(page, "show"):
                return "The page is not connected now."
            return await page.show(arguments)

        async def _run_job_agent(prompt: str, toolset: str = "research") -> str:
            from heare.reactive.agent.loop import AgentLoop
            from heare.reactive.tools import skills as skills_tool

            is_review = toolset == "review"
            whitelist: frozenset[str] | None = (
                frozenset({"memory", "skills", "session_search"}) if is_review else None
            )
            effective_toolset = "all" if is_review else toolset
            loop = AgentLoop(
                self.settings,
                tools=toolbox.view(whitelist=whitelist),
                approval_gate=None if is_review else self._child_gate,
                max_work_steps=16,
            )
            ctx_mgr = skills_tool.background_review_context() if is_review else nullcontext()
            raw_messages = [
                {
                    "role": "system",
                    "content": "You are running a scheduled background job. Be concise.",
                },
                {"role": "user", "content": prompt},
            ]
            with ctx_mgr:
                return await loop.complete(
                    raw_messages,
                    thread_id=f"job:{toolset}",
                    session_id=f"job:{toolset}",
                    toolset=effective_toolset,
                    is_background=True,
                )

        async def _deliver_job(job: Job, text: str) -> None:
            spoken = _plain_speech(text)
            if not spoken:
                return
            channel = "voice" if job.deliver == "voice" else "loops"
            self.core.hear(
                Message(
                    text=spoken,
                    channel=channel,
                    person=False,
                    verbatim=True,
                )
            )

        if self._job_store.get("daily-review") is None:
            self._job_store.create(
                id="daily-review",
                name="Daily review",
                schedule=f"0 {int(self.settings.review_hour) % 24} * * *",
                deliver="silent",
                toolset="review",
                enabled=bool(self.settings.review_enabled),
                prompt=(
                    "Review yesterday's sessions via session_search and save any durable facts, "
                    "user preferences, or reusable workflow skills using memory and skills. "
                    "If nothing new stands out, reply NO_REPLY."
                ),
            )
        self.jobs = JobScheduler(
            self._job_store,
            skills_dir=self._skills_dir,
            run_agent=_run_job_agent,
            deliver_fn=_deliver_job,
        )

        self._plugin_chat = _PluginChat(self.core.state, _record_said, _speak_aloud)
        self._plugin_show = _PluginShow(_show_on_page)
        self._plugin_skills = _PluginSkills(self._skills_dir)
        toolbox = Toolbox(
            bodies=lambda: self.bodies,
            profile=self.memory.profile,
            facts=self.facts,
        )
        self._toolbox = toolbox
        self._plugin_memory = toolbox._memory_tool

        async def _announce_delegate(profile: str, text: str) -> None:
            spoken = _plain_speech(text)
            if not spoken:
                return
            self.core.hear(
                Message(
                    text=spoken,
                    channel="loops",
                    person=False,
                    verbatim=True,
                )
            )

        self._delegator = Delegator(
            self.settings,
            self._toolbox,
            store=self._run_store,
            parent_run_id=lambda: self._chat.current_run_id,
            session_id=lambda: self._chat._session_id,
            approval_gate=self._child_gate,
            announce=_announce_delegate,
        )
        self._plugin_delegate = self._delegator
        self.core.attach_tools(toolbox)
        self._chat.attach_tools(toolbox)

    async def _child_gate(self, name: str, args: dict[str, Any]) -> tuple[bool, str]:
        """A child's outside-the-worktree action reaches the person."""
        if str(getattr(self.settings, "executor_mode", "") or "").strip() == "auto":
            return True, "auto"
        detail = _gate_detail(name, args).removeprefix(" · ") or _("(no arguments)")
        toolbox = getattr(self, "_toolbox", None)
        tier_of = getattr(toolbox, "tier", None)
        tier = tier_of(name) if callable(tier_of) else ""
        if not tier:
            tier = _gate_tier(name, args)
        return await self.core.ask_child(name.rsplit("__", 1)[-1], detail, tier)

    async def _allow_plugin(self, request: Any) -> bool:
        """Let plugin capabilities through the same gate as model tools."""
        if str(getattr(self.settings, "executor_mode", "") or "").strip() == "auto":
            return True
        if request.effect == "local":
            return True
        core = getattr(self, "core", None)
        if core is None:
            return False
        args = request.args if isinstance(request.args, dict) else {}
        detail = _gate_detail(request.capability, args).removeprefix(" · ") or _("(no arguments)")
        tier = "exec" if request.effect == "exec" else "write"
        allowed, _why = await core.ask_action(request.capability, detail, tier)
        return bool(allowed)

    async def review_now(self) -> Job | None:
        return await self.jobs.run_job("daily-review")

    async def run(self) -> None:
        """Live until cancelled: open the door, answer, hold intents."""
        from heare.api.server import serve
        from heare.plugin_host import PluginHost
        from heare.kernel import Kernel
        from heare.kernel.adapters import FsBackend
        from heare.kernel.process import ProcessSupervisor

        self.core.hydrate(self.journal.tail_messages())
        plugin_services: dict[str, Any] = {
            "chat": self._plugin_chat,
            "memory": self.memory,
            "memory_tool": self._plugin_memory,
            "skills": self._plugin_skills,
            "show": self._plugin_show,
            "delegate": self._plugin_delegate,
            "jobs": self.jobs,
            "runs": self._run_store(),
            "settings": self.settings,
        }
        plugin_kernel = Kernel(
            backend=FsBackend(Path(self.settings.memory_dir) / "plugins"),
            approver=_PluginApprover(self),
            services=plugin_services)
        supervisor = ProcessSupervisor()
        plugin_host = PluginHost(
            plugin_kernel, self.features, self._toolbox,
            supervisor=supervisor, autostart_processes=True,
            watch=True,
        )
        self._runner = await serve(
            self.core, self.settings, lambda: model_info(self.settings),
            mind=self.mind, features=self.features,
            show_bodies=lambda skilled: setattr(self, "bodies", skilled),
            plugin_host=plugin_host, plugin_services=plugin_services,
        )
        logs.say(_("the brain is at {url}").format(url=f"http://127.0.0.1:{self.settings.api_port}/"))
        self.jobs.start()
        try:
            await asyncio.gather(
                self.core.run(), self.journal.run(self.core.state),
            )
        finally:
            await plugin_host.aclose()
            plugin_host.close()
            await plugin_kernel.stop()
            await self.jobs.stop()
            await self._chat.aclose()


def _unpair(machine: str | None, pid: str | None) -> int:
    if not machine and not pid:
        print(_("unpair: name the machine, e.g. heare-brain unpair kitchen"),
              file=sys.stderr)
        return 1
    from heare.api import auth

    tokens = Path(Settings().part_tokens_file)
    status = 0
    if machine:
        target = f"machine@{machine}"
        if auth.revoke(tokens, target):
            print(f"revoked {target}")
        else:
            print(f"no such machine: {machine}", file=sys.stderr)
            status = 1
    if pid:
        if auth.revoke(tokens, pid):
            print(f"revoked {pid}")
        else:
            print(f"no such part: {pid}", file=sys.stderr)
            status = 1
    return status


def main() -> int:
    parser = argparse.ArgumentParser(prog="heare-brain")
    parser.add_argument(
        "command", nargs="?", default="run",
        choices=["run", "code", "review", "backup", "restore", "unpair"],
    )
    parser.add_argument(
        "file", nargs="?",
        help="restore: the backup to put back; unpair: the machine to forget",
    )
    parser.add_argument("--no-sound", action="store_true",
                        help="backup: without the recordings")
    parser.add_argument("--pid",
                        help="unpair: also take this part's key away")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    logs.setup(args.verbose)
    layout.settle()
    if args.command == "unpair":
        return _unpair(args.file, args.pid)
    if args.command == "backup":
        from heare.api.server import running
        made = backup.make(HOME, sound=not args.no_sound, version=running()["version"])
        print(made)
        outside = str(Settings().backup_external_dir or "")
        if outside:
            try:
                print(backup.send(made, outside, home=HOME)["at"])
            except backup.BackupError as exc:
                print(_("the backup is made, but its copy outside did not: {why}").format(
                    why=exc), file=sys.stderr)
                return 1
        return 0
    if args.command == "restore":
        if not args.file:
            parser.error(_("restore: name the backup file"))
        try:
            made = backup.stage(HOME, Path(args.file)).get("made")
        except backup.BackupError as exc:
            print(_("will not restore: {why}").format(why=exc), file=sys.stderr)
            return 1
        print(_("the backup of {made} is ready; it takes its place when the brain "
                "starts next time — restart heare").format(made=made))
        return 0
    if args.command == "code":
        settings = Settings()
        made = codes.make(Path(settings.pair_codes_file))
        print(made)
        # Where the person is, not where the code was made: the same code also
        # goes to their phone, so the browser can be opened on either.
        notify.carry(made, settings)
        return 0
    if args.command == "review":
        print(asyncio.run(Brain().review_now()))
        return 0
    lifeline.watch()
    if (done := backup.apply(HOME)) is not None:
        logs.say(_("restored from the backup {name}; what was there is in backups/{aside}").format(
            name=done["name"], aside=done["aside"]))
    try:
        asyncio.run(Brain().run())
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
