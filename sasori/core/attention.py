"""Deterministic attention & tact regulation without LLM-generated affect floats."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

HELD_AT_MOST = 12
FADE_HALF_LIFE_S = 3600.0
HABIT_WEIGHTS = (1.0, 0.35, 0.12, 0.05, 0.02)
CRITICAL_URGENCY = 0.96
MIN_TACT_THRESHOLD = 0.10
MAX_TACT_THRESHOLD = 0.95


@dataclass
class AttentionItem:
    """One unresolved thing competing for attention."""

    key: str
    summary: str
    care: float = 0.5
    pressing: float = 0.5
    said_count: int = 0
    carried: bool = False
    updated_at: float = field(default_factory=time.time)

    def decay(self, now: float) -> None:
        dt = max(0.0, now - self.updated_at)
        if dt <= 0.0:
            return
        factor = math.pow(0.5, dt / FADE_HALF_LIFE_S)
        if self.carried:
            self.pressing = 0.0
        else:
            self.care *= factor
            self.pressing = min(self.care, self.pressing)
        self.updated_at = now

    @property
    def habit_factor(self) -> float:
        idx = min(self.said_count, len(HABIT_WEIGHTS) - 1)
        return HABIT_WEIGHTS[idx]

    @property
    def effective_urgency(self) -> float:
        if self.carried:
            return 0.0
        return self.pressing * self.habit_factor


class AttentionEngine:
    """Deterministic tact, habituation backoff, self-echo filter, and bounded attention."""

    def __init__(self, base_tact: float = 0.45) -> None:
        self.base_tact = min(MAX_TACT_THRESHOLD, max(MIN_TACT_THRESHOLD, base_tact))
        self.items: dict[str, AttentionItem] = {}
        self.unanswered_outreaches: int = 0
        self.last_user_speech_at: float = 0.0

    def upsert(
        self,
        key: str,
        summary: str,
        *,
        care: float = 0.6,
        pressing: float = 0.6,
        now: float | None = None,
    ) -> None:
        ts = time.time() if now is None else now
        if key in self.items:
            item = self.items[key]
            item.summary = summary
            item.care = max(item.care, min(1.0, care))
            item.pressing = max(item.pressing, min(1.0, pressing))
            item.carried = False
            item.updated_at = ts
        else:
            self.items[key] = AttentionItem(
                key=key,
                summary=summary,
                care=min(1.0, max(0.0, care)),
                pressing=min(1.0, max(0.0, pressing)),
                updated_at=ts,
            )
            self._enforce_ceiling(ts)

    def _enforce_ceiling(self, now: float) -> None:
        if len(self.items) <= HELD_AT_MOST:
            return
        for item in self.items.values():
            item.decay(now)
        ranked = sorted(
            self.items.values(),
            key=lambda it: (not it.carried, it.care, it.pressing),
            reverse=True,
        )
        self.items = {it.key: it for it in ranked[:HELD_AT_MOST]}

    def record_user_turn(self, *, person: bool, addressed: bool, now: float | None = None) -> None:
        """Only authentic user speech resets outreach habituation (self-echo guard)."""
        if not person:
            return
        ts = time.time() if now is None else now
        self.last_user_speech_at = ts
        if addressed:
            self.unanswered_outreaches = 0

    def record_proactive_outreach(self, key: str | None = None) -> None:
        self.unanswered_outreaches += 1
        if key and key in self.items:
            item = self.items[key]
            item.said_count += 1
            item.pressing = 0.0

    def mark_carried(self, key: str) -> None:
        if key in self.items:
            self.items[key].carried = True
            self.items[key].pressing = 0.0

    def tact_threshold(
        self,
        *,
        user_focused: bool = False,
        user_frustrated: bool = False,
        quiet_hours: bool = False,
    ) -> float:
        """Compute bounded threshold in [0.10, 0.95] so critical urgency (>=0.96) always breaks through."""
        threshold = self.base_tact
        if user_focused:
            threshold += 0.30
        if user_frustrated:
            threshold += 0.25
        if quiet_hours:
            threshold += 0.30
        habit_penalty = min(0.25, self.unanswered_outreaches * 0.08)
        threshold += habit_penalty
        return round(min(MAX_TACT_THRESHOLD, max(MIN_TACT_THRESHOLD, threshold)), 4)

    def should_speak(
        self,
        *,
        person: bool,
        addressed: bool,
        urgency: float,
        user_focused: bool = False,
        user_frustrated: bool = False,
        quiet_hours: bool = False,
    ) -> bool:
        """Decide whether to speak aloud vs remain silent and absorb."""
        if urgency >= CRITICAL_URGENCY:
            return True
        if not person:
            return False
        if addressed:
            return True
        if user_focused or quiet_hours:
            return False
        threshold = self.tact_threshold(
            user_focused=user_focused,
            user_frustrated=user_frustrated,
            quiet_hours=quiet_hours,
        )
        idx = min(self.unanswered_outreaches, len(HABIT_WEIGHTS) - 1)
        effective = urgency * HABIT_WEIGHTS[idx]
        return effective > threshold

    def verbalize(self, now: float | None = None) -> str:
        """Return one qualitative sentence for prompt context — never raw floats."""
        ts = time.time() if now is None else now
        for item in self.items.values():
            item.decay(ts)
        active = [it for it in self.items.values() if not it.carried and it.effective_urgency > 0.15]
        if not active:
            return "Nothing urgent is pressing right now."
        top = max(active, key=lambda it: it.effective_urgency)
        return f"On your mind right now: {top.summary}."
