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
from heare.core import Core
from heare.proactive import Engine, Intents
from heare.sleep import ReviewRun, Sleep
from heare.features import build_features
from heare.reactive.agent.language import for_language
from heare.memory.contracts import ReviewReport
from heare.mind import Mind

logger = logging.getLogger("heare.brain")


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

        self.features = build_features(self)
        self._runner: Any = None

    def _build_reactive_loop(self, names: set[str]) -> None:
        """Loop 1 (foreground): conversation, LLM graph, prompt, and delegation."""
        from heare.api.pins import PinStore
        from heare.reactive.agent.chat import Chat
        from heare.reactive.agent.judge import Judge
        from heare.reactive.agent.llm import resolve_llm, stream_chat_events
        from heare.core.forms import Task
        from heare.reactive.tools.dispatch import FEEDBACK_MARKER, VerifyVerdict, root_request
        from heare.reactive.tools.route import NATIVE as route_native, Router
        from heare.reactive.tools.skills import render_index

        async def _approval_gate(name: str, args: dict[str, Any]) -> tuple[bool, str]:
            if str(getattr(self.settings, "executor_mode", "") or "").strip() == "auto":
                return True, ""
            if not name.startswith("mcp__"):
                return True, ""
            cmd = str(args.get("command") or "").strip()
            detail = f" (`{cmd}`)" if cmd else ""
            return False, _("Allow {name}{detail}?").format(name=name, detail=detail)

        self._chat = Chat(
            self.settings,
            checkpoint_db=Path(self.settings.memory_dir) / "graph_checkpoints.sqlite",
            on_verb=lambda name, args: self.core.state.emit("verb", name=name, arguments=args),
            approval_gate=_approval_gate,
        )

        async def _build_prompt() -> str:
            base = await persona.prompt(
                self.core.state.around, self.bodies.parts() if self.bodies else None,
                identity=self.settings.identity_file,
                mood=lambda: self.engine.mood(),
                hands=bool(self.core.executors),
            )
            extras: list[str] = []
            index = render_index(self._skills_dir, max_chars=256)
            if index:
                extras.append(f"[local skills]\n{index}\n[/local skills]")
            inner = self.engine.consume_inner_note()
            if inner:
                extras.append(inner)
            if extras:
                return f"{base}\n\n" + "\n\n".join(extras)
            return base

        def _delegate_context() -> str:
            parts: list[str] = []
            prof = self.memory.profile.render()
            if prof:
                parts.append(prof[:1200])
            top_facts = self.facts.current()[:5]
            if top_facts:
                parts.append(
                    "[confirmed facts]\n"
                    + "\n".join(f"- {f.predicate}: {f.value}" for f in top_facts)
                    + "\n[/confirmed facts]"
                )
            sk = render_index(self._skills_dir, max_chars=256)
            if sk:
                parts.append(f"[local skills]\n{sk}\n[/local skills]")
            return "\n\n".join(parts)

        async def _delegate_ask(system: str, user: str) -> str:
            provider = str(getattr(self.settings, "delegate_provider", "") or "") or None
            cfg = resolve_llm(self.settings, provider)
            parts: list[str] = []
            messages = [{"role": "system", "content": system},
                        {"role": "user", "content": user}]
            async for event in stream_chat_events(messages, cfg, temperature=0.2):
                if event.get("type") == "delta":
                    parts.append(event["text"])
            return "".join(parts).strip()

        async def _verify_task(task: Task) -> VerifyVerdict:
            return await self._chat.structured(
                [
                    {
                        "role": "system",
                        "content": (
                            "Verify whether the executor's result satisfies the user's request. "
                            "Return 'accept' if complete or clearly answered; 'retry_with_feedback' "
                            "only if a concrete fixable gap remains; 'ask_user' if user input is needed."
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"Request: {task.request}\n"
                            f"Status: {task.status}\n"
                            f"Result:\n{task.result[:3000]}"
                        ),
                    },
                ],
                VerifyVerdict,
            )

        def _retry_task(task: Task, feedback: str) -> None:
            root = root_request(task.request)
            self.core.delegate(
                f"{root}{FEEDBACK_MARKER} {feedback}",
                follows=True,
                hand=task.executor,
            )

        self.core = Core(
            self._chat,
            memory=self.memory,
            delegator=Router(
                self.settings, lambda: self.core.state.tasks,
                expected=lambda: (Path(self.settings.parts_dir) / route_native / "heare.json").is_file(),
                present=lambda: list(self.core.executors.values()),
                context=_delegate_context,
                ask_llm=_delegate_ask,
                verify_fn=_verify_task,
                retry_fn=_retry_task),
            gate=Judge(self.settings),
            prompt=_build_prompt,
            names=names, judge=lambda: persona.JUDGE,
            words=lambda: for_language(self.settings.language),
            # LangGraph owns compaction, epoch handoff, and session_search; avoid duplicates in Core.
            fit=None,
            auto_recall=False,
        )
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
        from heare.reactive.tools import Toolbox

        async def _record_said(text: str, channel: str) -> None:
            self.core.history.append({"role": "assistant", "content": text})
            await self.memory.keep("assistant", text, channel)

        toolbox = Toolbox(
            memory=self.core.memory, state=self.core.state,
            delegate=self.core.delegate, stop=self.core.stop_all,
            undo=lambda hand: self.core.delegate(
                _("put back the last change"), hand=hand, verb="undo"),
            plan=lambda request, hand: self.core.delegate(
                request, hand=hand, verb="plan"),
            recent=lambda hand: self.core.delegate(
                _("what was done lately"), hand=hand, verb="sessions"),
            continue_work=lambda request, session, hand, fork: self.core.delegate(
                request, hand=hand, session=session,
                verb="fork" if fork else ""),
            words=lambda: self.core.words,
            has_executors=lambda: bool(self.core.executors),
            reminders=self.intents,
            hands=lambda: [(e.id, e.name, e.machine, e.about)
                           for e in self.core.executors.values()],
            bodies=lambda: self.bodies,
            pins=self.pins,
            plans=self.engine,
            profile=self.memory.profile,
            facts=self.facts,
            skills_dir=self._skills_dir,
            record_said=_record_said,
            await_task=self.core.wait_task,
            inline_wait_s=1.8,
        )
        self.core.attach_tools(toolbox)
        self._chat.attach_tools(toolbox)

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
        from heare.reactive.tools import route
        from heare.reach.remote import RemoteExecutor

        self.core.hydrate(self.journal.tail_messages())
        self._runner = await serve(
            self.core, self.settings, lambda: model_info(self.settings),
            make_executor=lambda id, name, about, machine: route.executor(
                id, name, about, machine, RemoteExecutor,
                lambda: list(self.core.executors.values()),
                lambda: self.core.state.tasks),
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
        print(backup.make(HOME, sound=not args.no_sound, version=running()["version"]))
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
