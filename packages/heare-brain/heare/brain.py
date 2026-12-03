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
import time as clock
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from heare import layout, logs
from heare import lifeline
from heare.core import i18n
from heare.core.i18n import _
from heare.prompt import persona
from heare.tools.ports import Bodies
from heare.api import backup
from heare.api import notify
from heare.api import pair as codes
from heare.config import HOME, Settings
from heare.core import Core
from heare.engine import Engine, Intents
from heare.features import build_features
from heare.language import for_language
from heare.memory.contracts import ReviewReport
from heare.memory.review import last_reviewed, mark_reviewed, notice
from heare.mind import Mind

logger = logging.getLogger("heare.brain")

# How often a pass turns heard words into proposed facts. The first one
# comes after the interval, never during startup.
CONSOLIDATE_EVERY_S = 5 * 60.0

# A failed daily review is retried rather than skipped until tomorrow.
REVIEW_RETRY_S = 15 * 60.0

# The hour used when the file holds something that is not an hour of the day.
DEFAULT_REVIEW_HOUR = 4

# How many missed days a single run will catch up on. A week is enough to
# survive a holiday without turning one startup into a month of model
# calls; older days stay unreviewed by choice.
REVIEW_CATCH_UP_DAYS = 7


@dataclass(frozen=True)
class ReviewRun:
    """What one run of the daily review did: a report, or nothing to do.

    ``already`` is separate from an empty report on purpose: the page's
    «Review now» said done whether it had reviewed a day or skipped one,
    and the person could not tell a success from a no-op.
    """

    day: date | None = None
    report: ReviewReport | None = None
    already: bool = False


def next_review_at(now: float, hour: int) -> float:
    """The next local ``hour:00``; today's if it is still ahead."""
    hour = int(hour) % 24
    moment = datetime.fromtimestamp(now)
    when = datetime.combine(moment.date(), time(hour=hour))
    if when.timestamp() <= now:
        when += timedelta(days=1)
    return when.timestamp()


def next_review_day(last: date | None, today: date) -> date | None:
    """The day a review owes next, or None when there is nothing due.

    A missing marker means yesterday: the first review is the last whole
    day. A marker older than the catch-up window moves forward a week at a
    time rather than replaying a month, and a marker that already covers
    yesterday means the next review is tomorrow's.
    """
    yesterday = today - timedelta(days=1)
    if last is None:
        return yesterday
    if (yesterday - last).days > REVIEW_CATCH_UP_DAYS:
        last = yesterday - timedelta(days=REVIEW_CATCH_UP_DAYS)
    target = last + timedelta(days=1)
    return None if target > yesterday else target


def model_info(settings: Settings) -> dict:
    """Which model is answering — and whether it is the one that was chosen.

    A chosen provider with no key falls back to another, and that has to be
    visible: the old dashboard showed a choice that changed nothing.
    """
    from heare.model.llm import resolve_llm
    from heare.model.providers import PROVIDERS

    wanted = str(settings.llm_provider or "deepseek").lower()
    logging.getLogger("heare.model.llm").disabled = True
    try:
        cfg = resolve_llm(settings)
    except RuntimeError as exc:
        return {"wanted": wanted, "error": str(exc),
                "name": persona.name(settings.identity_file)}
    finally:
        logging.getLogger("heare.model.llm").disabled = False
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
        from heare.model.chat import Chat
        from heare.model.route import NATIVE as route_native, Router
        from heare.model.judge import Judge
        from heare.tools import Toolbox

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
        self._chat = Chat(
            self.settings,
            checkpoint_db=Path(self.settings.memory_dir) / "graph_checkpoints.sqlite",
            on_verb=lambda name, args: self.core.state.emit("verb", name=name, arguments=args),
        )
        async def _build_prompt() -> str:
            from heare.tools.skills import render_index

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
            from heare.tools.skills import render_index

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

        self.core = Core(
            self._chat,
            memory=self.memory,
            delegator=Router(
                self.settings, lambda: self.core.state.tasks,
                expected=lambda: (Path(self.settings.parts_dir) / route_native / "heare.json").is_file(),
                present=lambda: list(self.core.executors.values()),
                context=_delegate_context),
            gate=Judge(self.settings),
            prompt=_build_prompt,
            names=names, judge=lambda: persona.JUDGE,
            words=lambda: for_language(self.settings.language),
            # LangGraph owns compaction, epoch handoff, and session_search; avoid duplicates in Core.
            fit=None,
            auto_recall=False,
        )
        # Hands are a body: they register over the door and are added then.
        # The brain itself holds no agent's process.
        from heare.engine.critic import Critic
        from heare.engine.gate import LoopVerdictSchema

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
        from heare.api.pins import PinStore
        self.pins = PinStore(Path(self.settings.memory_dir) / "sessions" / "pins.json",
                             self.core.state.emit)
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
        )
        self.core.attach_tools(toolbox)
        self._chat.attach_tools(toolbox)
        self._review_lock = asyncio.Lock()
        self._consolidate_lock = asyncio.Lock()
        self.features = build_features(self)
        self._runner: Any = None

    async def consolidate_once(self) -> ReviewReport:
        """One learning pass, shared by the clock and the page. It reuses
        the consolidation cursor: the old regex pass is no longer run here,
        and that cursor already sits at the end of the journal."""
        async with self._consolidate_lock:
            report = await notice(
                self.facts, self.journal, self.core.model,
                state_path=Path(self.settings.memory_dir) / "consolidate.json",
            )
        if report.error:
            raise RuntimeError(report.error)
        if report.added:
            logger.info("learned %d fact(s)", report.added)
        return report

    async def _consolidate(self) -> None:
        while True:
            await asyncio.sleep(CONSOLIDATE_EVERY_S)
            try:
                await self.consolidate_once()
            except Exception:
                logger.exception("consolidation failed (non-fatal)")

    async def review_once(self) -> ReviewRun:
        """Review the day that is due, and mark it only when it succeeded."""
        async with self._review_lock:
            root = Path(self.settings.memory_dir)
            last = last_reviewed(root)
            due = next_review_day(last, date.today())
            if due is None:
                return ReviewRun(day=last, already=True)
            report = await self.review_now(due)
            if report.error is None:
                mark_reviewed(root, due)
                if report.added:
                    logger.info(
                        "daily review for %s added %d fact(s)",
                        due, report.added,
                    )
                await self.reflect_once()
            else:
                logger.warning(
                    "daily review for %s failed: %s", due, report.error)
            return ReviewRun(day=due, report=report)

    async def reflect_once(self):
        from heare.tools.reflect import ReflectResult, reflect_once as _reflect_once

        chat = getattr(self, "_chat", None)
        if chat is None or not hasattr(chat, "structured"):
            return ReflectResult()
        return await _reflect_once(
            chat,
            profile=self.memory.profile,
            facts=self.facts,
            skills_dir=self._skills_dir,
        )

    async def review_now(self, day: date | None = None) -> ReviewReport:
        from heare.memory.review import review_day

        if day is None:
            day = date.today() - timedelta(days=1)
        return await review_day(
            self.facts, self.journal, self.core.model, day=day
        )

    async def _review(self) -> None:
        """Wait for the hour, then catch up one day at a time.

        Settings are read again every minute, so turning the review off or
        moving its hour does not need a restart. The loop never returns on a
        disabled review: it waits and looks again.
        """
        while True:
            if not bool(self.settings.review_enabled):
                await asyncio.sleep(60.0)
                continue
            now = clock.time()
            try:
                hour = int(self.settings.review_hour)
                if not 0 <= hour <= 23:
                    raise ValueError(f"not an hour: {hour}")
            except (TypeError, ValueError):
                logger.warning(
                    "review_hour is not an hour of the day (%r); using %d",
                    self.settings.review_hour, DEFAULT_REVIEW_HOUR)
                hour = DEFAULT_REVIEW_HOUR
            gate = datetime.combine(date.today(), time(hour=hour)).timestamp()
            if now < gate:
                await asyncio.sleep(min(60.0, gate - now))
                continue
            root = Path(self.settings.memory_dir)
            if next_review_day(last_reviewed(root), date.today()) is None:
                when = next_review_at(now, hour)
                await asyncio.sleep(min(60.0, max(1.0, when - now)))
                continue
            try:
                run = await self.review_once()
            except Exception:
                logger.exception("daily review failed (non-fatal)")
                await asyncio.sleep(REVIEW_RETRY_S)
                continue
            if run.already or run.report is None:
                when = next_review_at(now, hour)
                await asyncio.sleep(min(60.0, max(1.0, when - now)))
                continue
            if run.report.error:
                await asyncio.sleep(REVIEW_RETRY_S)

    async def run(self) -> None:
        """Live until cancelled: open the door, answer, hold intents."""
        from heare.api.server import serve
        from heare.model import route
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
                self._consolidate(), self._review(),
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
