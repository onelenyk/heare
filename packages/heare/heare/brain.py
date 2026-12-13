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
import sys
import time
from datetime import date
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
from heare.proactive import Engine, Intents
from heare.sleep import ReviewRun, Sleep
from heare.features import build_features
from heare.reactive.agent.language import for_language
from heare.memory.contracts import ReviewReport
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


DETAIL_LIMIT = 4000


def _clip_detail(said: str) -> str:
    return said[:DETAIL_LIMIT] + ("…" if len(said) > DETAIL_LIMIT else "")


def _gate_detail(name: str, args: dict[str, Any]) -> str:
    """The one thing the person is allowing, in their own words: the command,
    the path, or the fields that make a merge or rollback unambiguous."""
    if name in {"merge", "merge_rollback"}:
        keys = (("repo", "repo"), ("target", "target"), ("sha", "sha"),
                ("merge", "merge"), ("previous", "previous"), ("check", "check"))
        parts = [
            f"{label}={_clip_detail(' '.join(str(args[key]).split()))}"
            for key, label in keys if key in args and str(args[key]).strip()
        ]
        return " · " + " · ".join(parts) if parts else ""
    for key in ("command", "check", "path", "patch", "content", "task", "text"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return " · " + _clip_detail(" ".join(value.split()))
    if args:
        return " · " + _clip_detail(str(args))
    return ""


def _gate_tier(name: str, args: dict[str, Any]) -> str:
    """The kind of call when the tool itself did not say: a command or a
    merge check is exec, anything else that changes the machine is a write."""
    if name in {"merge", "merge_rollback"}:
        return "exec"
    if str(args.get("command") or args.get("check") or "").strip():
        return "exec"
    return "write"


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
        self.intents = Intents(self.settings.intents_path)
        self.memory = Book(
            self.settings.db_path, names=sorted(names),
            profile_dir=self.settings.memory_dir, journal=self.journal,
            facts=self.facts,
        )
        self.mind = Mind(
            self.facts, self.intents, self.settings,
            journal=self.journal, memory=self.memory,
        )
        # What is said to the person follows the language chosen on the page.
        i18n.choose(lambda: str(self.settings.language))
        # The door owns the registry and hands its reader over when it opens.
        self.bodies: Bodies | None = None
        self._skills_dir = Path(self.settings.memory_dir).parent / "skills"

        self._build_reactive_loop(names)
        self._build_proactive_loop()
        self._attach_reactive_tools()
        self._build_background_loops()

        self.features = build_features(self)
        self._runner: Any = None

    async def _stop_runs(self) -> int:
        """«Стоп» reaches delegated tasks and background loops."""
        delegator = getattr(self, "_delegator", None)
        loops = getattr(self, "loops", None)
        stopped = await delegator.stop_all() if delegator is not None else 0
        stopped += await loops.stop_all() if loops is not None else 0
        return stopped

    async def _delegate_task(
        self,
        tasks: list[str],
        *,
        profile: str = "work",
        background: bool = False,
    ) -> str:
        return await self._delegator.run(tasks, profile=profile, background=background)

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
        from heare.api.pins import PinStore
        from heare.reactive.agent.chat import Chat
        from heare.reactive.agent.judge import Judge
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

        self._chat = Chat(
            self.settings,
            checkpoint_db=Path(self.settings.memory_dir) / "graph_checkpoints.sqlite",
            on_verb=lambda name, args, call_id: self.core.state.emit(
                "verb", name=name, arguments=args, id=call_id),
            on_verb_result=lambda name, args, ok, ms, result, call_id: self.core.state.emit(
                "verb_result", name=name, arguments=args, ok=ok, ms=ms, result=result,
                id=call_id),
            approval_gate=_approval_gate,
        )

        async def _build_prompt() -> str:
            base = await persona.prompt(
                self.core.state.around, self.bodies.parts() if self.bodies else None,
                identity=self.settings.identity_file,
                mood=lambda: self.engine.mood(),
                hands=bool(
                    self.core.state.tasks or (self.bodies and self.bodies.skilled())
                ),
            )
            extras: list[str] = []
            index = render_index(self._skills_dir, max_chars=256)
            if index:
                extras.append(f"[local skills]\n{index}\n[/local skills]")
            inner = self.engine.consume_inner_note()
            if inner:
                extras.append(inner)
            if hasattr(self, "loops"):
                notes = self.loops.notes.render()
                if notes:
                    extras.append(notes)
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
        self.core.stop_runs = self._stop_runs
        self.pins = PinStore(
            Path(self.settings.memory_dir) / "sessions" / "pins.json",
            self.core.state.emit,
        )

    def _build_proactive_loop(self) -> None:
        """Loop 2 (background): attention, critic, proactive engine, and sleep."""
        from heare.proactive.critic import Critic
        from heare.proactive.gate import LoopVerdictSchema

        async def _critic_structured(
            system_prompt: str, user_prompt: str, schema: type[LoopVerdictSchema]
        ) -> LoopVerdictSchema:
            return await self._chat.structured(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                schema,
            )

        self.critic = Critic(structured_call=_critic_structured)
        self.engine = Engine(
            self.intents, state=self.core.state, speak=self.core.hear,
            quiet=(self.settings.quiet_from, self.settings.quiet_to),
            daily_limit=int(self.settings.unsolicited_per_day),
            attention_path=self.settings.intents_path.with_name("attention.json"),
            open_loop=lambda text: for_language(self.settings.language).open_loop(text),
            evaluator=self.critic.evaluate,
        )
        self.sleep = Sleep(
            settings=self.settings,
            facts=self.facts,
            journal=self.journal,
            profile=self.memory.profile,
            model=self.core.model,
            chat=self._chat,
            skills_dir=lambda: self._skills_dir,
        )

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

        toolbox = Toolbox(
            memory=self.core.memory, state=self.core.state,
            reminders=self.intents,
            bodies=lambda: self.bodies,
            pins=self.pins,
            plans=self.engine,
            profile=self.memory.profile,
            facts=self.facts,
            skills_dir=self._skills_dir,
            record_said=_record_said,
            speak_aloud=_speak_aloud,
            merge=self._merge,
            merge_rollback=self._merge_rollback,
            delegate_task=self._delegate_task,
        )
        self._toolbox = toolbox

        async def _announce_delegate(profile: str, text: str) -> None:
            self.core.hear(
                Message(
                    text=text,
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

    async def _merge(self, repo: str, sha: str, target: str, check: str,
                     reviewed: str) -> str:
        from heare.reactive.agent.merge_queue import MergeGate, run_merge

        gate = MergeGate(repo, target, check)
        result = await run_merge(
            gate, sha, store=self._run_store(),
            parent_run_id=self._chat.current_run_id,
        )
        return result.report()

    async def _merge_rollback(self, repo: str, target: str, merge_sha: str,
                              previous: str) -> str:
        from heare.reactive.agent.merge_queue import MergeGate, run_rollback

        gate = MergeGate(repo, target, "true")
        result = await run_rollback(
            gate, merge_sha, previous, store=self._run_store(),
            parent_run_id=self._chat.current_run_id,
        )
        if result.merged:
            return (f"Rolled {target} back from {merge_sha[:10]} to "
                    f"{previous[:10]}.")
        return f"Did not roll back: {result.reason or result.status}."

    def _build_background_loops(self) -> None:
        """Isolated parallel background loops (`LOOPS: tuple[LoopSpec, ...]`)."""
        from heare.reactive.agent.llm import resolve_llm, role_llm
        from heare.reactive.agent.loop import AgentLoop
        from heare.reactive.agent.run_store import Run
        from heare.reactive.loops import LoopRunner, LoopSpec, SteerCallback

        async def _execute_loop(
            spec: LoopSpec,
            messages: list[dict[str, Any]],
            steer: SteerCallback | None = None,
        ) -> str:
            provider, model = role_llm(self.settings, spec.name)
            cost_cap = float(getattr(self.settings, f"{spec.name}_cost_cap", 0.0) or 0.0)
            try:
                cfg = resolve_llm(self.settings, provider, model)
                identity: dict[str, Any] = {"provider": cfg.provider, "model": cfg.model}
            except RuntimeError:
                identity = {
                    k: v for k, v in (("provider", provider), ("model", model)) if v
                }

            store = self._run_store()
            rid = f"{spec.name}-{time.time_ns()}"
            store.start(
                Run(
                    run_id=rid,
                    role=spec.name,
                    parent_run_id=self._chat.current_run_id,
                    workspace=spec.toolset,
                    executor="native",
                    model_identity=identity,
                )
            )
            worker = AgentLoop(
                self.settings,
                provider=provider,
                model=model,
                max_cost=cost_cap,
                steer=steer,
                tools=self._toolbox,
                approval_gate=self._child_gate,
                max_tool_steps=spec.max_tool_steps,
                max_work_steps=spec.max_tool_steps,
            )
            verbs = [
                schema
                for schema, _fn in self._toolbox.verbs(toolset=spec.toolset).values()
            ]
            buf: list[str] = []
            status = "done"
            interrupted = False
            try:
                async for ev in worker.run(
                    messages,
                    verbs,
                    thread_id=f"loop:{spec.name}:{self._chat._session_id}",
                    session_id=self._chat._session_id,
                    session_epoch=0,
                    handoff_summary="",
                    pinned_invariants=[],
                    toolset=spec.toolset,
                    is_background=True,
                ):
                    kind = ev.get("type")
                    if kind == "interrupt":
                        status = "stopped"
                        interrupted = True
                        break
                    if kind == "delta":
                        buf.append(str(ev.get("text") or ""))
            except asyncio.CancelledError:
                status = "stopped"
                raise
            except Exception:
                status = "failed"
                raise
            finally:
                text = "".join(buf).strip()
                store.finish(rid, status, {"summary": text})
            if interrupted:
                return ""
            return "".join(buf)

        async def _announce(spec: LoopSpec, text: str) -> None:
            self.core.hear(
                Message(
                    text=text,
                    channel="loops",
                    person=False,
                    verbatim=True,
                )
            )

        self.loops = LoopRunner(
            state=self.core.state,
            execute=_execute_loop,
            history=lambda limit: list(self.core.history[-limit:]),
            session_id=lambda: self._chat._session_id,
            announce=_announce,
        )

    async def consolidate_once(self) -> ReviewReport:
        return await self.sleep.consolidate_once()

    async def review_once(self) -> ReviewRun:
        return await self.sleep.review_once()

    async def reflect_once(self) -> Any:
        return await self.sleep.reflect_once()

    async def review_now(self, day: date | None = None) -> ReviewReport:
        return await self.sleep.review_now(day)

    async def run(self) -> None:
        """Live until cancelled: open the door, answer, hold intents."""
        from heare.api.server import serve

        self.core.hydrate(self.journal.tail_messages())
        self._runner = await serve(
            self.core, self.settings, lambda: model_info(self.settings),
            mind=self.mind, features=self.features,
            engine=self.engine,
            show_bodies=lambda skilled: setattr(self, "bodies", skilled),
            pins=self.pins,
        )
        logs.say(_("the brain is at {url}").format(url=f"http://127.0.0.1:{self.settings.api_port}/"))
        try:
            await asyncio.gather(
                self.core.run(), self.engine.run(), self.journal.run(self.core.state),
                self.sleep.run_consolidate(), self.sleep.run_review(),
                self.loops.run(),
            )
        finally:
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
