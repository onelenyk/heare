"""Two-phase heartbeat engine with qualitative attention and deterministic MergeGate.

Phase 1 (0 tokens): processes ``heard``, ``task``, due ``REMINDER`` (verbatim),
and due ``CHECK`` wakeups. Only wakes Phase 2 when an unevaluated trigger
exists, the user is present and idle, quiet hours / ``MergeGate`` / adaptive
cooldown / daily budget all permit it.

Phase 2 (``LoopVerdictSchema``): first-token ``verdict: Literal["SILENT", "SIGNAL"]``.
``SILENT`` costs zero daily budget and zero cooldown; ``MergeGate`` drops
``stale_epoch`` and ``echo_chamber`` remarks deterministically.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable

from heare.core import Message
from heare.core.conversation import RESULT_PREFIX
from heare.core.i18n import _
from heare.proactive.attention import Attention, Thing
from heare.proactive.gate import BASE_GAP_S, LoopVerdictSchema, MergeGate
from heare.proactive.intent import ANSWERS, ATTENTION, CHECK, REMINDER, Intent, ref, tag, tagged
from heare.proactive.store import Intents
from heare.logs import say

logger = logging.getLogger("heare.proactive")

TICK_S = 30.0
ATTENTION_SAVE_S = 60.0
ATTENTION_HOLD_S = 3 * 24 * 3600.0
PLAN_MOMENT_S = 10 * 60.0
WORK_NEWS_S = 2 * 3600
NEWS_PER_BREATH = 3

_WORTH_TELLING = {"done": "task_done", "failed": "task_failed"}
_FEELING = {
    "running": "task_opened",
    "done": "task_done",
    "failed": "task_failed",
    "stopped": "task_done",
}

ON_MIND_PREFIX = (
    "[on your mind] Nothing is finished: this is a thing you have been "
    "carrying. Bring it up in one or two sentences, in the person's language, "
    "as your own thought — not as a report, and do not say it is done. "
    "What is open:"
)

SPOKE_S = 10 * 60.0


def _minutes(hhmm: str) -> int | None:
    try:
        hours, minutes = (int(part) for part in str(hhmm).split(":", 1))
    except ValueError:
        return None
    if not (0 <= hours < 24 and 0 <= minutes < 60):
        return None
    return hours * 60 + minutes


class Engine:
    """Watches core events; holds intents; delivers via 2-phase pulse + MergeGate."""

    def __init__(
        self,
        intents: Intents,
        *,
        state: Any = None,
        speak: Any = None,
        gap: float = BASE_GAP_S,
        tick: float = TICK_S,
        now: Callable[[], float] = time.time,
        quiet: tuple[str, str] = ("22:00", "08:00"),
        daily_limit: int = 1,
        attention: Attention | None = None,
        attention_path: Path | None = None,
        open_loop: Any = None,
        evaluator: Callable[
            [list[Intent]], LoopVerdictSchema | Awaitable[LoopVerdictSchema]
        ] | None = None,
    ) -> None:
        self._intents = intents
        self._state = state
        self._speak = speak
        self._now = now
        self._tick = tick
        self._heard_at: float | None = None
        self._quiet_from = _minutes(quiet[0])
        self._quiet_to = _minutes(quiet[1])
        if self._quiet_from == self._quiet_to:
            self._quiet_from = self._quiet_to = None
        self._daily_limit = max(0, int(daily_limit))
        self._attention_path = Path(attention_path) if attention_path is not None else None
        if attention is None and self._attention_path is not None:
            path = self._attention_path
            if not path.exists():
                legacy = path.with_name("soma.json")
                if legacy.exists():
                    path = legacy
            attention = Attention.load(path)
        self._attention = attention
        self._attention_at = self._now() if attention is not None else None
        self._attention_saved_at: float | None = None
        self._last_attention_thing: str | None = None
        self._seen_running: set[int] = set()
        self._open_loop = open_loop
        self._evaluator = evaluator
        self._blocked = ""
        self.gate = MergeGate(gap_s=gap)

    def note(self, event: Any) -> None:
        """Phase 1 (0 tokens): ingest one event, then run delivery & advance."""
        kind = getattr(event, "kind", "")
        if kind == "heard" and event.data.get("person", True):
            self._heard_at = self._now()
            self.gate.advance_epoch(new_user_turn=True)
            self._the_person_spoke()
            self._catch_plan(event)
        elif kind == "task":
            self._hold(event)
        self._deliver_due()
        self._advance()

    def _catch_plan(self, event: Any) -> None:
        if self._attention is None or self._open_loop is None:
            return
        phrase = self._open_loop(str(event.data.get("text") or ""))
        if not phrase:
            return
        digest = hashlib.sha1(phrase.lower().encode("utf-8")).hexdigest()[:10]
        self._attention.feed("plan_said", thing_id=f"plan:{digest}", kind="promise", label=phrase)
        say(f"engine: caught a plan {phrase[:60]!r}")

    def _reference(self, data: Any) -> str:
        task_id = int(data.get("id"))
        started = data.get("started")
        if started is None and self._state is not None:
            task = getattr(self._state, "tasks", {}).get(task_id)
            started = getattr(task, "started", None)
        return ref(started, task_id)

    def _hold(self, event: Any) -> None:
        data = event.data
        status = str(data.get("status") or "")
        news = str(data.get("news") or "").strip()
        reference = self._reference(data)
        if self._attention is not None:
            feeling = _FEELING.get(status)
            if feeling:
                label = str(data.get("request") or news)[:200]
                self._attention.feed(feeling, thing_id=reference, kind="task", label=label)
                if status in ("done", "stopped"):
                    self._retire(reference)
        why = _WORTH_TELLING.get(status)
        if why is None or not news:
            return
        self._intents.hold(
            what=news[:1000], why=why, weight=2,
            about=tag("task", reference), until=self._fresh_until(self._now()),
        )
        say(f"engine: held {why} {reference}")

    def _advance(self) -> None:
        if self._attention is None:
            return
        now = self._now()
        if self._attention_at is not None and now > self._attention_at:
            self._attention.tick(now - self._attention_at)
        self._attention_at = now
        self._forget_released(now)
        self._watch_tasks()
        self._hold_from_attention(now)
        self._save_attention(now)

    def _retire(self, reference: str) -> None:
        now = self._now()
        about = tag(ATTENTION, reference)
        for intent in self._intents.alive(now):
            if intent.about == about:
                self._intents.done(intent, status="dropped", at=now)

    def _watch_tasks(self) -> None:
        if self._attention is None or self._state is None:
            return
        tasks = getattr(self._state, "tasks", None)
        if not isinstance(tasks, dict):
            return
        for task in tasks.values():
            if getattr(task, "status", "") != "running" or task.id in self._seen_running:
                continue
            self._seen_running.add(task.id)
            self._attention.feed(
                "task_opened", thing_id=ref(getattr(task, "started", None), task.id),
                kind="task", label=str(task.request)[:200],
            )

    def _hold_from_attention(self, now: float) -> None:
        item: Thing | None = self._attention.hottest() if self._attention is not None else None
        if item is None:
            return
        about = tag(ATTENTION, item.id)
        if self._intents.waiting(about):
            return
        what = item.label or item.id
        weight = 3 if item.state == "failed" else 2
        soon = now + PLAN_MOMENT_S if item.kind == "promise" else now
        self._intents.hold(
            what=what, why=ATTENTION, weight=weight,
            about=about, not_before=soon, until=now + ATTENTION_HOLD_S,
        )
        say(f"engine: held open {item.id} ({item.state})")

    def _forget_released(self, now: float) -> None:
        if self._attention is None:
            return
        for intent in self._intents.alive(now):
            reference = tagged(intent.about, ATTENTION)
            if reference is None:
                continue
            item = self._attention.thing(reference)
            if item is None or item.state not in ("alive", "failed"):
                self._intents.done(intent, status="dropped", at=now)

    def mood(self) -> str:
        return self._attention.state() if self._attention is not None else ""

    def consume_inner_note(self) -> str:
        """Pop any deferred ``MergeGate`` urge for injection into the next turn."""
        slot = self.gate.pop_urge(self._now())
        if slot is None:
            return ""
        kind, text, _cause = slot
        return f"[inner]\n[{kind}] {text}\n[/inner]"

    def plans(self) -> list[dict[str, Any]]:
        if self._attention is None:
            return []
        out: list[dict[str, Any]] = []
        for item in self._attention.things:
            if item.state not in ("alive", "failed"):
                continue
            out.append({
                "id": item.id, "label": item.label or item.id,
                "kind": item.kind, "state": item.state,
                "said": item.raise_count, "carried": item.carried,
            })
        return sorted(out, key=lambda p: (0 if p["state"] == "failed" else 1, p["said"]))

    def merge_plans(self, keep: str, drop: str, label: str = "") -> bool:
        if self._attention is None or not self._attention.merge(keep, drop, label):
            return False
        if self._last_attention_thing == drop:
            self._last_attention_thing = keep
        now = self._now()
        about = tag(ATTENTION, drop)
        for intent in self._intents.alive(now):
            if intent.about == about:
                self._intents.done(intent, status="dropped", at=now)
        say(f"engine: merged {drop} into {keep}")
        return True

    def held(self) -> list[Intent]:
        return sorted(
            self._intents.alive(self._now()),
            key=lambda intent: (-intent.weight, intent.made),
        )

    def say_now(self, intent_id: int) -> bool:
        intent = self._intents.get(intent_id)
        if intent is None or not intent.alive(self._now()):
            return False
        self._deliver([intent])
        return True

    def drop(self, intent_id: int) -> bool:
        intent = self._intents.get(intent_id)
        if intent is None or not intent.alive(self._now()):
            return False
        self._intents.done(intent, status="dropped")
        if self._attention is not None and intent.why == ATTENTION:
            reference = tagged(intent.about, ATTENTION)
            if reference is not None:
                self._attention.spoke(reference, spent=False)
        say(f"engine: dropped {intent_id} by hand")
        return True

    def _save_attention(self, now: float) -> None:
        if self._attention is None or self._attention_path is None:
            return
        if self._attention_saved_at is not None and now - self._attention_saved_at < ATTENTION_SAVE_S:
            return
        self._attention.save(self._attention_path)
        self._attention_saved_at = now

    def _the_person_spoke(self) -> None:
        if self.gate.note_person_reply(self._now()):
            if self._attention is not None and self._last_attention_thing is not None:
                self._attention.engage(self._last_attention_thing)
                self._last_attention_thing = None
                say("engine: answered; the gap narrows")

    def _fresh_until(self, now: float) -> float:
        until = now + WORK_NEWS_S
        if self._is_quiet(until):
            until = self._quiet_ends(until) + WORK_NEWS_S
        return until

    def _is_quiet(self, when: float) -> bool:
        if self._quiet_from is None or self._quiet_to is None:
            return False
        moment = datetime.fromtimestamp(when)
        minute = moment.hour * 60 + moment.minute
        if self._quiet_from < self._quiet_to:
            return self._quiet_from <= minute < self._quiet_to
        return minute >= self._quiet_from or minute < self._quiet_to

    def _quiet_ends(self, when: float) -> float:
        if self._quiet_to is None:
            return when
        moment = datetime.fromtimestamp(when)
        end = moment.replace(
            hour=self._quiet_to // 60, minute=self._quiet_to % 60,
            second=0, microsecond=0,
        )
        if end <= moment:
            end += timedelta(days=1)
        return end.timestamp()

    def _news_left(self, now: float) -> int:
        return max(0, self._daily_limit - self._intents.news_delivered(now))

    def _evaluate_phase2(
        self,
        proactive: list[Intent],
        *,
        now: float,
        cause_event_id: str = "",
        verdict: LoopVerdictSchema | None = None,
    ) -> list[Intent]:
        """Phase 2: run ``LoopVerdictSchema`` + ``MergeGate``.

        ``SILENT`` marks triggers evaluated without spending daily budget or cooldown.
        """
        if not proactive:
            return []
        snap_epoch = self.gate.epoch
        if verdict is None:
            if self._evaluator is not None:
                raw = self._evaluator(proactive)
                if inspect.isawaitable(raw):
                    # Sync path cannot await; defer to async tick unless caller awaits.
                    return []
                verdict = raw
            else:
                verdict = LoopVerdictSchema(
                    verdict="SIGNAL",
                    kind="urge",
                    text="; ".join(i.what for i in proactive),
                )
        decision = self.gate.admit(
            verdict,
            based_on_epoch=snap_epoch,
            cause_event_id=cause_event_id,
            origin="engine",
            phase=getattr(self._state, "phase", "idle") if self._state is not None else "idle",
            now=now,
        )
        if not decision.admitted:
            if decision.reason == "silent":
                for intent in proactive:
                    self._mark_evaluated(intent, now)
            say(f"engine: phase2 dropped ({decision.reason})")
            return []
        if cause_event_id:
            self.gate.record_emitted_event("engine", cause_event_id)
        return proactive

    async def _deliver_due_async(self) -> None:
        """Async Phase-1 + Phase-2 delivery used by ``Engine.run()``."""
        if self._evaluator is not None and inspect.iscoroutinefunction(self._evaluator):
            if self._speak is None or not self._present_and_idle():
                self._deliver_due()
                return
            now = self._now()
            held = self._intents.alive(now)
            due = held if self._waited() else []
            proactive_raw = [i for i in due if i.why not in ANSWERS and i.why != REMINDER]
            if proactive_raw and self.gate.idle_state == "open" and self._news_left(now) > 0:
                quiet_now = self._is_quiet(now)
                allowed = [i for i in proactive_raw if not quiet_now or i.quiet_override]
                if allowed:
                    candidates = allowed[: min(self._news_left(now), NEWS_PER_BREATH)]
                    verdict = await self._evaluator(candidates)
                    chosen = [i for i in due if i.why in ANSWERS or i.why == REMINDER]
                    chosen += self._evaluate_phase2(
                        candidates, now=now, cause_event_id=f"intent:{candidates[0].id}",
                        verdict=verdict,
                    )
                    if chosen:
                        self._blocked = ""
                        self._deliver(chosen)
                        return
        self._deliver_due()

    def _mark_evaluated(self, intent: Intent, now: float) -> None:
        self._intents.done(intent, status="dropped", at=now)
        if self._attention is not None and intent.why == ATTENTION:
            reference = tagged(intent.about, ATTENTION)
            if reference is not None:
                item = self._attention.thing(reference)
                if item is not None:
                    item.evaluated = True

    def _deliver_due(self) -> None:
        """Phase 1 gate -> direct delivery for reminders/answers, Phase 2 for proactive."""
        if self._speak is None:
            return
        now = self._now()
        self._forget_released(now)
        self._intents.forget(now)
        held = self._intents.alive(now)
        answers = [i for i in held if i.why in ANSWERS]
        if not self._present_and_idle():
            self._silent("away or mid-turn", held)
            return
        due = held if self._waited() else []
        reminders = [i for i in due if i.why == REMINDER]
        proactive_raw = [i for i in due if i.why not in ANSWERS and i.why != REMINDER]

        proactive: list[Intent] = []
        if proactive_raw:
            quiet_now = self._is_quiet(now)
            allowed_by_quiet = [i for i in proactive_raw if not quiet_now or i.quiet_override]
            budget = self._news_left(now)
            if allowed_by_quiet and budget > 0 and self.gate.idle_state == "open":
                candidates = allowed_by_quiet[: min(budget, NEWS_PER_BREATH)]
                cause_id = f"intent:{candidates[0].id}"
                proactive = self._evaluate_phase2(candidates, now=now, cause_event_id=cause_id)
        elif self.gate.has_pending_urge(now) and not self._is_quiet(now) and self._news_left(now) > 0:
            slot = self.gate.pop_urge(now)
            if slot is not None and self.gate.idle_state == "open":
                _kind, text, _cause = slot
                self._speak(Message(text=f"{ON_MIND_PREFIX}\n— {text}", channel="engine", person=False))
                self.gate.record_spoken(now)
                return

        chosen = reminders + answers + proactive
        if not chosen:
            self._silent(self._why_silent(held, now), held)
            return
        self._blocked = ""
        self._deliver(chosen)

    def _silent(self, reason: str, held: list[Intent]) -> None:
        if not held or not reason or reason == self._blocked:
            return
        self._blocked = reason
        say(f"engine: silent, {reason}")

    def _why_silent(self, held: list[Intent], now: float) -> str:
        if not any(i.why in ANSWERS for i in held) and not self._waited():
            return "too soon after the last remark"
        news = [i for i in held if i.why not in ANSWERS and i.why != REMINDER]
        if news and self._is_quiet(now) and not any(i.quiet_override for i in news):
            return "quiet hours"
        if news and self._news_left(now) <= 0:
            return "the daily budget is spent"
        return ""

    def _waited(self) -> bool:
        return self.gate.waited(self._now())

    def _present_and_idle(self) -> bool:
        if self._state is None:
            return True
        spoke = self._heard_at is not None and self._now() - self._heard_at <= SPOKE_S
        if not spoke:
            present = self._state.around_any("present")
            if present is not None and not present:
                return False
        return getattr(self._state, "phase", "idle") == "idle"

    def _deliver(self, intents: list[Intent]) -> None:
        reminders = [i for i in intents if i.why == REMINDER]
        on_mind = [i for i in intents if i.why in (ATTENTION, CHECK)]
        news = [i for i in intents if i.why not in (REMINDER, ATTENTION, CHECK)]
        if reminders:
            self._speak(Message(
                text=_("Reminder: {what}").format(what="; ".join(i.what for i in reminders)),
                channel="engine", person=False, verbatim=True,
            ))
        if news:
            lines = "\n".join(f"— {i.what}" for i in news)
            self._speak(Message(text=f"{RESULT_PREFIX}\n{lines}", channel="engine", person=False))
        if on_mind:
            lines = "\n".join(f"— {i.what}" for i in on_mind)
            self._speak(Message(text=f"{ON_MIND_PREFIX}\n{lines}", channel="engine", person=False))
        now = self._now()
        if self.gate.record_spoken(now):
            if self._attention is not None and self._last_attention_thing is not None:
                self._attention.ignored()
                self._last_attention_thing = None
                say("engine: no answer; the gap widens")
        for intent in intents:
            self._intents.done(intent, at=now)
            if self._attention is not None and intent.why == ATTENTION:
                reference = tagged(intent.about, ATTENTION)
                if reference is not None:
                    self._attention.spoke(reference)
                    self._last_attention_thing = reference
        say(f"engine: said {len(reminders)} reminder(s), {len(news)} news, {len(on_mind)} on the mind")

    async def run(self) -> None:
        if self._state is None:
            return
        reader = self._state.subscribe()
        while True:
            try:
                try:
                    event = await asyncio.wait_for(reader.get(), timeout=self._tick)
                except TimeoutError:
                    await self._deliver_due_async()
                    self._advance()
                    continue
                self.note(event)
            except Exception:
                logger.exception("the engine could not keep an intent")
