"""First-token-committed verdict schema and deterministic epoch MergeGate.

Ported from ``sasori/runtime/monitor.py`` to keep ``engine.py`` compact while
enforcing:
- ``verdict: Literal["SILENT", "SIGNAL"]`` as the first field
- ``epoch`` stale-reply protection (TOCTOU across user turns)
- ``cause_event_id`` echo-chamber guard (no self-triggering on own remarks)
- TTL-bounded ``urge_slot`` and ``idle_state`` ("open" | "cooldown")
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

VerdictKind = Literal["context", "urge", "risk"]

BASE_GAP_S = 4 * 60.0
MIN_GAP_S = 60.0
MAX_GAP_S = 30 * 60.0
ANSWERED_S = 90.0
BOLDER = 0.6
SHYER = 1.5


class LoopVerdictSchema(BaseModel):
    """Structured Phase-2 heartbeat verdict.

    ``verdict`` is intentionally the first field (First-Token Commitment) so a
    model commits to ``SILENT`` before generating any justification text.
    """

    verdict: Literal["SILENT", "SIGNAL"] = Field(
        default="SILENT",
        description="SILENT unless novel, relevant right now, and worth interrupting.",
    )
    kind: VerdictKind = Field(
        default="context",
        description="Nature of the signal when verdict is SIGNAL.",
    )
    text: str = Field(
        default="",
        description="1-2 concise sentences when verdict is SIGNAL; empty when SILENT.",
    )


@dataclass(frozen=True)
class MergeDecision:
    admitted: bool
    reason: str
    kind: VerdictKind = "context"
    text: str = ""


@dataclass
class MergeGate:
    """Deterministic epoch and echo-chamber gate for Phase-2 heartbeat remarks."""

    epoch: int = 0
    idle_state: Literal["open", "cooldown"] = "open"
    urge_slot: tuple[VerdictKind, str, str] | None = None  # (kind, text, cause_event_id)
    urge_expires_at: float = 0.0
    gap_s: float = BASE_GAP_S
    ready_at: float | None = None
    last_spoke: float | None = None
    answered: bool = True
    _emitted_causes: dict[str, tuple[int, str]] = field(default_factory=dict)

    def waited(self, now: float) -> bool:
        """True once the adaptive cooldown since the last remark has elapsed."""
        return self.ready_at is None or now >= self.ready_at

    def note_person_reply(self, now: float) -> bool:
        """Narrow the cooldown when the person replies promptly; returns True if engaged."""
        if self.answered or self.last_spoke is None:
            return False
        if now - self.last_spoke <= ANSWERED_S:
            self.answered = True
            self.gap_s = max(MIN_GAP_S, self.gap_s * BOLDER)
            self.ready_at = self.last_spoke + self.gap_s
            return True
        return False

    def record_spoken(self, now: float) -> bool:
        """Record an outgoing remark and widen cooldown if the prior one went unanswered."""
        ignored = (
            self.last_spoke is not None
            and not self.answered
            and now - self.last_spoke > ANSWERED_S
        )
        if ignored:
            self.gap_s = min(MAX_GAP_S, self.gap_s * SHYER)
        self.last_spoke = now
        self.ready_at = now + self.gap_s
        self.answered = False
        return ignored

    def advance_epoch(self, *, new_user_turn: bool = False) -> int:
        """Increment epoch on any new user turn and reopen idle outreach."""
        self.epoch += 1
        if new_user_turn:
            self.idle_state = "open"
        return self.epoch

    def record_emitted_event(self, origin: str, event_id: str) -> None:
        if event_id:
            self._emitted_causes[origin] = (self.epoch, event_id)

    def _is_echo(self, origin: str, cause_event_id: str) -> bool:
        if not cause_event_id:
            return False
        return self._emitted_causes.get(origin) == (self.epoch, cause_event_id)

    def has_pending_urge(self, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        if self.urge_slot is None:
            return False
        if ts >= self.urge_expires_at:
            self.urge_slot = None
            return False
        return True

    def pop_urge(self, now: float | None = None) -> tuple[VerdictKind, str, str] | None:
        if not self.has_pending_urge(now):
            return None
        slot = self.urge_slot
        self.urge_slot = None
        return slot

    def admit(
        self,
        schema: LoopVerdictSchema,
        *,
        based_on_epoch: int,
        cause_event_id: str = "",
        origin: str = "engine",
        phase: str = "idle",
        now: float | None = None,
        urge_ttl_s: float = 300.0,
    ) -> MergeDecision:
        ts = time.monotonic() if now is None else now
        text = (schema.text or "").strip()
        if schema.verdict != "SIGNAL" or not text:
            return MergeDecision(admitted=False, reason="silent", kind=schema.kind)
        if based_on_epoch != self.epoch:
            return MergeDecision(admitted=False, reason="stale_epoch", kind=schema.kind)
        if self._is_echo(origin, cause_event_id):
            return MergeDecision(admitted=False, reason="echo_chamber", kind=schema.kind)
        if phase != "idle" and schema.kind != "risk":
            self.urge_slot = (schema.kind, text, cause_event_id)
            self.urge_expires_at = ts + urge_ttl_s
            return MergeDecision(admitted=False, reason="buffered_urge", kind=schema.kind, text=text)
        if schema.kind != "risk" and self.idle_state != "open":
            return MergeDecision(admitted=False, reason="idle_cooldown", kind=schema.kind)
        if schema.kind != "risk":
            self.idle_state = "cooldown"
        return MergeDecision(admitted=True, reason="admitted", kind=schema.kind, text=text)
