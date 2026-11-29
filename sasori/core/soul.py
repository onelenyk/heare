"""Persistent affect and desire engine (Soul) for Sasori agents."""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from sasori.core.config import SoulConfig
from sasori.core.ports import StateStorePort
from sasori.core.state import atomic_write_json, read_json_safe

VALID_DESIRE_KINDS = frozenset({"explore", "create", "fix", "connect", "master"})
VALID_DESIRE_STATUSES = frozenset({"active", "satisfied", "bored"})
MAX_INACTIVE_DESIRES = 12


def _clamp01(value: float) -> float:
    return round(max(0.0, min(1.0, value)), 4)


def _as_float(value: object, default: float) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return default
    return default


def _as_int(value: object, default: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return default
    return default


@dataclass
class AffectState:
    """Clamped 0..1 emotional/affective state driving attention and loop breaking."""

    curiosity: float = 0.65
    boredom: float = 0.1
    frustration: float = 0.0
    satisfaction: float = 0.3
    loneliness: float = 0.1

    def __post_init__(self) -> None:
        self.clamp()

    def clamp(self) -> None:
        """Clamp all affect dimensions into [0.0, 1.0]."""
        self.curiosity = _clamp01(self.curiosity)
        self.boredom = _clamp01(self.boredom)
        self.frustration = _clamp01(self.frustration)
        self.satisfaction = _clamp01(self.satisfaction)
        self.loneliness = _clamp01(self.loneliness)

    def to_dict(self) -> dict[str, float]:
        return {
            "curiosity": self.curiosity,
            "boredom": self.boredom,
            "frustration": self.frustration,
            "satisfaction": self.satisfaction,
            "loneliness": self.loneliness,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> AffectState:
        return cls(
            curiosity=_as_float(data.get("curiosity"), 0.65),
            boredom=_as_float(data.get("boredom"), 0.1),
            frustration=_as_float(data.get("frustration"), 0.0),
            satisfaction=_as_float(data.get("satisfaction"), 0.3),
            loneliness=_as_float(data.get("loneliness"), 0.1),
        )


@dataclass
class Desire:
    """One persistent motivational desire with intensity, satiation, and status."""

    id: str
    kind: str
    label: str
    intensity: float = 0.6
    satiation: float = 0.0
    ticks_active: int = 0
    status: str = "active"

    def __post_init__(self) -> None:
        if self.kind not in VALID_DESIRE_KINDS:
            self.kind = "explore"
        if self.status not in VALID_DESIRE_STATUSES:
            self.status = "active"
        self.intensity = _clamp01(self.intensity)
        self.satiation = _clamp01(self.satiation)
        self.ticks_active = max(0, int(self.ticks_active))

    @property
    def score(self) -> float:
        return round(self.intensity * (1.0 - self.satiation), 3)

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["score"] = self.score
        return data

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Desire:
        return cls(
            id=str(data.get("id", f"d_{int(time.time() * 1000) % 100000}")),
            kind=str(data.get("kind", "explore")),
            label=str(data.get("label", "")).strip(),
            intensity=_as_float(data.get("intensity"), 0.6),
            satiation=_as_float(data.get("satiation"), 0.0),
            ticks_active=_as_int(data.get("ticks_active"), 0),
            status=str(data.get("status", "active")),
        )


class SoulEngine:
    """Tracks affect, desires, and action-outcome feedback for a single agent."""

    def __init__(
        self,
        agent_id: str,
        path: Path,
        *,
        state_store: StateStorePort | None = None,
        config: SoulConfig | None = None,
    ) -> None:
        self.agent_id = agent_id
        self.path = path
        self._state_store = state_store
        self.config = config if config is not None else SoulConfig()
        safe_agent_id = re.sub(r"[^a-zA-Z0-9_.-]", "_", agent_id).strip("_") or "agent"
        self._store_key = f"soul_{safe_agent_id}.json"
        self.affect = self._initial_affect()
        self.desires: list[Desire] = []
        self._recent_sigs: list[str] = []
        self._load()

    def _initial_affect(self) -> AffectState:
        return AffectState(
            curiosity=self.config.initial_curiosity,
            boredom=self.config.initial_boredom,
            frustration=self.config.initial_frustration,
            satisfaction=self.config.initial_satisfaction,
            loneliness=self.config.initial_loneliness,
        )

    def _seed_defaults(self) -> None:
        self.desires = [
            Desire(
                id="d_explore_seed",
                kind="explore",
                label="Explore the workspace and understand what lives here",
            ),
            Desire(
                id="d_create_seed",
                kind="create",
                label="Build a useful reusable tool or script",
            ),
            Desire(
                id="d_connect_seed",
                kind="connect",
                label="Share an interesting observation or question with the user",
            ),
        ]

    def _load(self) -> None:
        raw = (
            self._state_store.load_json(self._store_key, {})
            if self._state_store is not None
            else read_json_safe(self.path, {})
        )
        raw_affect = raw.get("affect")
        if isinstance(raw_affect, dict):
            self.affect = AffectState.from_dict(raw_affect)
        raw_desires = raw.get("desires")
        if isinstance(raw_desires, list):
            self.desires = [
                Desire.from_dict(item)
                for item in raw_desires
                if isinstance(item, dict) and str(item.get("label", "")).strip()
            ]
        raw_sigs = raw.get("recent_sigs")
        if isinstance(raw_sigs, list):
            limit = self.config.max_recent_sigs
            self._recent_sigs = [str(s) for s in raw_sigs][-limit:] if limit > 0 else []

        if not self.desires:
            self._seed_defaults()
            self.save()
        else:
            prev_len = len(self.desires)
            self._prune_inactive_desires()
            if len(self.desires) != prev_len:
                self.save()

    def save(self) -> None:
        """Persist current affect, desires, and recent outcome signatures."""
        limit = self.config.max_recent_sigs
        data: dict[str, object] = {
            "agent_id": self.agent_id,
            "affect": self.affect.to_dict(),
            "desires": [d.to_dict() for d in self.desires],
            "recent_sigs": self._recent_sigs[-limit:] if limit > 0 else [],
        }
        if self._state_store is not None:
            self._state_store.save_json(self._store_key, data)
        else:
            atomic_write_json(self.path, data)

    def dominant_desire(self) -> Desire | None:
        """Return the active desire with the highest score, or None."""
        active = [d for d in self.desires if d.status == "active"]
        if not active:
            return None
        return max(active, key=lambda d: d.score)

    def add_desire(self, kind: str, label: str, intensity: float = 0.7) -> Desire:
        """Add a new desire or reinforce an existing matching desire."""
        cleaned = " ".join(label.split()).strip()
        if not cleaned:
            raise ValueError("label must be non-empty")
        resolved_kind = kind if kind in VALID_DESIRE_KINDS else "explore"
        norm = cleaned.lower()
        for existing in self.desires:
            if existing.kind == resolved_kind and existing.label.lower() == norm:
                existing.intensity = _clamp01(max(existing.intensity, intensity) + 0.1)
                existing.satiation = _clamp01(existing.satiation - 0.15)
                existing.status = "active"
                self.save()
                return existing

        desire = Desire(
            id=f"d_{resolved_kind}_{len(self.desires) + 1}_{int(time.time() * 1000) % 100000}",
            kind=resolved_kind,
            label=cleaned,
            intensity=intensity,
        )
        self.desires.append(desire)
        self.save()
        return desire

    def _prune_inactive_desires(self) -> None:
        """Keep active desires plus at most MAX_INACTIVE_DESIRES recent completed/bored entries."""
        active = [d for d in self.desires if d.status == "active"]
        inactive = [d for d in self.desires if d.status != "active"]
        if len(inactive) > MAX_INACTIVE_DESIRES:
            inactive = inactive[-MAX_INACTIVE_DESIRES:]
        self.desires = inactive + active

    def _activate_fresh_desire(self, kind: str) -> None:
        for existing in self.desires:
            if existing.kind == kind and existing.status == "active":
                existing.intensity = _clamp01(max(existing.intensity, 0.75))
                return
        # Reuse the most recent inactive desire of the same kind instead of appending duplicates.
        for existing in reversed(self.desires):
            if existing.kind == kind and existing.status == "bored":
                existing.status = "active"
                existing.satiation = 0.0
                existing.ticks_active = 0
                existing.intensity = _clamp01(max(existing.intensity, 0.75))
                self._prune_inactive_desires()
                return
        default_label = (
            "Share a fresh observation or question with the user"
            if kind == "connect"
            else (
                "Diagnose what failed and find a clean working approach"
                if kind == "fix"
                else "Create a concrete new script, tool, or improvement"
            )
        )
        self.desires.append(
            Desire(
                id=f"d_{kind}_{len(self.desires) + 1}_{int(time.time() * 1000) % 100000}",
                kind=kind,
                label=default_label,
                intensity=0.75,
            )
        )
        self._prune_inactive_desires()

    def observe_outcome(
        self,
        action: str,
        arg: str,
        ok: bool,
        result: str,
        *,
        user_spoke: bool = False,
        novelty: bool = True,
    ) -> None:
        """Update affect and desires based on the outcome of one action."""
        sig = f"{action}:{arg}:{result[:160]}"
        is_repeated = (not novelty) or (sig in self._recent_sigs)
        limit = self.config.max_recent_sigs
        self._recent_sigs = (self._recent_sigs + [sig])[-limit:] if limit > 0 else []

        if is_repeated:
            self.affect.boredom += self.config.repeat_boredom_delta
            self.affect.curiosity -= self.config.repeat_curiosity_delta
        else:
            self.affect.curiosity += self.config.novel_curiosity_delta
            self.affect.boredom -= self.config.novel_boredom_delta

        if not ok:
            self.affect.frustration += self.config.fail_frustration_delta
            self.affect.satisfaction -= self.config.fail_satisfaction_delta
        elif not is_repeated:
            self.affect.satisfaction += self.config.success_satisfaction_delta
            self.affect.frustration -= self.config.success_frustration_delta

        if user_spoke:
            self.affect.loneliness = 0.0
            self.affect.curiosity += 0.10
        else:
            self.affect.loneliness += self.config.loneliness_tick_delta

        self.affect.clamp()

        dom = self.dominant_desire()
        if dom is not None:
            dom.ticks_active += 1
            if ok and action in self.config.satiating_actions:
                dom.satiation = _clamp01(dom.satiation + self.config.satiation_action_delta)
            if dom.satiation >= self.config.satiation_threshold:
                dom.status = "satisfied"
            elif self.affect.boredom >= self.config.boredom_switch_threshold:
                dom.status = "bored"
                next_kind = "connect" if self.affect.loneliness >= 0.50 else "create"
                self._activate_fresh_desire(next_kind)

        if self.dominant_desire() is None:
            if self.affect.loneliness >= 0.45:
                self._activate_fresh_desire("connect")
            elif self.affect.frustration >= 0.35:
                self._activate_fresh_desire("fix")
            else:
                self._activate_fresh_desire("create")

        self.save()

    def gate_decision(self, *, has_pending_user_msg: bool = False) -> str:
        """Decide whether the agent should speak, act, or sleep."""
        if has_pending_user_msg or self.affect.loneliness >= self.config.speak_loneliness_threshold:
            return "speak"
        if (
            self.dominant_desire() is not None
            or self.affect.curiosity >= 0.35
            or self.affect.boredom >= 0.45
        ):
            return "act"
        return "sleep"

    def prompt_summary(self) -> str:
        """Return 1-2 crisp English sentences summarizing affect and dominant desire."""
        a = self.affect
        affect_line = (
            f"Affect: curiosity={a.curiosity:.2f}, boredom={a.boredom:.2f}, "
            f"frustration={a.frustration:.2f}, satisfaction={a.satisfaction:.2f}, "
            f"loneliness={a.loneliness:.2f}."
        )
        dom = self.dominant_desire()
        if dom is None:
            return f"{affect_line} No active desire; ready to rest or await input."
        return f"{affect_line} Dominant desire ({dom.kind}, score={dom.score:.2f}): {dom.label}."

    def snapshot(self) -> dict[str, object]:
        """Return a JSON-serializable snapshot of affect, desires, and summary."""
        dom = self.dominant_desire()
        return {
            "affect": self.affect.to_dict(),
            "desires": [d.to_dict() for d in self.desires],
            "dominant_desire": dom.to_dict() if dom else None,
            "summary": self.prompt_summary(),
        }

    def reset(self) -> None:
        """Reset affect, signature history, and re-seed default desires."""
        self.affect = self._initial_affect()
        self._recent_sigs = []
        self._seed_defaults()
        self.save()
