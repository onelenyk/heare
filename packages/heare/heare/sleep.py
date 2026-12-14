"""Sleep cycles: background consolidation, daily review, and reflection."""

from __future__ import annotations

import asyncio
import json
import logging
import time as clock
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

from heare.config import Settings
from heare.memory.contracts import ReviewReport
from heare.memory.review import last_reviewed, mark_reviewed, notice
from heare.reactive.tools import skills as skills_tool
from heare.reactive.tools.memory import MemoryTool

logger = logging.getLogger("heare.sleep")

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


class Sleep:
    """Background memory consolidation, daily review, and reflection."""

    def __init__(
        self,
        *,
        settings: Settings,
        facts: Any,
        journal: Any,
        profile: Any,
        model: Any,
        chat: Any,
        skills_dir: Path | Callable[[], Path] | None = None,
    ) -> None:
        self._settings = settings
        self._facts = facts
        self._journal = journal
        self._profile = profile
        self._model = model
        self._chat = chat
        self._skills_dir = skills_dir
        self._review_lock = asyncio.Lock()
        self._consolidate_lock = asyncio.Lock()

    async def consolidate_once(self) -> ReviewReport:
        """One learning pass, shared by the clock and the page."""
        async with self._consolidate_lock:
            report = await notice(
                self._facts, self._journal, self._model,
                state_path=Path(self._settings.memory_dir) / "consolidate.json",
            )
        if report.error:
            raise RuntimeError(report.error)
        if report.added:
            logger.info("learned %d fact(s)", report.added)
        return report

    async def run_consolidate(self) -> None:
        while True:
            await asyncio.sleep(CONSOLIDATE_EVERY_S)
            try:
                await self.consolidate_once()
            except Exception:
                logger.exception("consolidation failed (non-fatal)")

    async def review_once(self) -> ReviewRun:
        """Review the day that is due, and mark it only when it succeeded."""
        async with self._review_lock:
            root = Path(self._settings.memory_dir)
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

    async def reflect_once(self) -> ReflectResult:
        if self._chat is None or not hasattr(self._chat, "structured"):
            return ReflectResult()
        skills_dir = self._skills_dir() if callable(self._skills_dir) else self._skills_dir
        if skills_dir is None:
            return ReflectResult()
        return await reflect_once(
            self._chat,
            profile=self._profile,
            facts=self._facts,
            skills_dir=skills_dir,
        )

    async def review_now(self, day: date | None = None) -> ReviewReport:
        from heare.memory.review import review_day

        if day is None:
            day = date.today() - timedelta(days=1)
        return await review_day(
            self._facts, self._journal, self._model, day=day
        )

    async def run_review(self) -> None:
        """Wait for the hour, then catch up one day at a time.

        Settings are read again every minute, so turning the review off or
        moving its hour does not need a restart. The loop never returns on a
        disabled review: it waits and looks again.
        """
        while True:
            if not bool(self._settings.review_enabled):
                await asyncio.sleep(60.0)
                continue
            now = clock.time()
            try:
                hour = int(self._settings.review_hour)
                if not 0 <= hour <= 23:
                    raise ValueError(f"not an hour: {hour}")
            except (TypeError, ValueError):
                logger.warning(
                    "review_hour is not an hour of the day (%r); using %d",
                    self._settings.review_hour, DEFAULT_REVIEW_HOUR)
                hour = DEFAULT_REVIEW_HOUR
            gate = datetime.combine(date.today(), time(hour=hour)).timestamp()
            if now < gate:
                await asyncio.sleep(min(60.0, gate - now))
                continue
            root = Path(self._settings.memory_dir)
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


class _ProfileUpdate(BaseModel):
    target: Literal["user", "threads", "goals"]
    action: Literal["add", "replace", "remove"] = "add"
    content: str = ""
    old_text: str = ""


class _SkillDraft(BaseModel):
    name: str
    description: str
    content: str
    category: str = ""


class ReflectOutput(BaseModel):
    """Structured output returned by a background reflection pass."""

    profile_updates: list[_ProfileUpdate] = Field(default_factory=list)
    skills: list[_SkillDraft] = Field(default_factory=list)


@dataclass(frozen=True)
class ReflectResult:
    profile_applied: int = 0
    skills_applied: int = 0
    error: str | None = None


async def reflect_once(
    chat: Any,
    *,
    profile: Any,
    facts: Any,
    skills_dir: Path,
) -> ReflectResult:
    """Run one structured reflection pass and apply safe memory/skill updates."""
    recent_facts = facts.current()[:15] if facts is not None else []
    if not recent_facts:
        return ReflectResult()

    facts_text = "\n".join(f"- [{f.subject}.{f.predicate}] {f.value}" for f in recent_facts)
    prof_text = profile.render() if profile is not None else ""
    skills_idx = skills_tool.render_index(skills_dir, max_chars=512)

    messages = [
        {
            "role": "system",
            "content": (
                "You are running a quiet background reflection pass. "
                "Distill only durable, non-duplicate profile updates or reusable "
                "procedural skills. Return empty lists if nothing new needs saving."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Recent confirmed facts:\n{facts_text}\n\n"
                f"Current profile:\n{prof_text or '(empty)'}\n\n"
                f"Existing local skills:\n{skills_idx or '(none)'}"
            ),
        },
    ]

    try:
        out: ReflectOutput = await chat.structured(messages, ReflectOutput)
    except Exception as exc:
        logger.warning("reflect pass failed: %s", exc)
        return ReflectResult(error=str(exc))

    mem = MemoryTool(profile, facts)
    profile_applied = 0
    for item in out.profile_updates[:5]:
        res = json.loads(
            await mem.run(
                {
                    "target": item.target,
                    "action": item.action,
                    "content": item.content,
                    "old_text": item.old_text,
                }
            )
        )
        if res.get("ok"):
            profile_applied += 1

    skills_applied = 0
    existing = {s["name"] for s in skills_tool.list_skills(skills_dir)}
    for sk in out.skills[:3]:
        action = "update" if sk.name.strip().lower() in existing else "create"
        res = json.loads(
            await skills_tool.run(
                skills_dir,
                {
                    "action": action,
                    "name": sk.name,
                    "category": sk.category,
                    "description": sk.description,
                    "content": sk.content,
                },
            )
        )
        if res.get("ok"):
            skills_applied += 1

    return ReflectResult(profile_applied=profile_applied, skills_applied=skills_applied)

