"""Developmental life-stage engine for Sasori agents."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path

from sasori.core.ports import StateStorePort
from sasori.core.state import atomic_write_json, read_json_safe

LIFE_STAGES: tuple[str, ...] = ("infant", "crawler", "walker", "worker")

_INFANT_TOOLS: frozenset[str] = frozenset({"sense", "rest", "signal"})
_CRAWLER_TOOLS: frozenset[str] = _INFANT_TOOLS | frozenset(
    {"list_files", "read_file", "search_code", "remember", "recall"}
)
_WALKER_TOOLS: frozenset[str] = _CRAWLER_TOOLS | frozenset(
    {"write_file", "write_patch", "create_puppet", "run_tests"}
)
_WORKER_TOOLS: frozenset[str] = _WALKER_TOOLS | frozenset({"take_job", "submit_job"})

_STAGE_TOOLS: dict[str, frozenset[str]] = {
    "infant": _INFANT_TOOLS,
    "crawler": _CRAWLER_TOOLS,
    "walker": _WALKER_TOOLS,
    "worker": _WORKER_TOOLS,
}

_XP_BY_ACTION: dict[str, int] = {
    "sense": 6,
    "signal": 6,
    "read_file": 8,
    "remember": 8,
    "create_puppet": 15,
    "write_file": 15,
    "submit_job": 25,
}

_DEFAULT_IDENTITY_NOTE = "Just born. Learning to sense and stay balanced."


def _clamp_energy(value: float) -> float:
    return round(max(0.0, min(100.0, value)), 2)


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
class LifeState:
    """Persistent developmental state of an agent across life stages."""

    stage: str = "infant"
    energy: float = 75.0
    credits: int = 20
    xp: int = 0
    ticks_alive: int = 0
    sense_count: int = 0
    files_explored: int = 0
    memories_stored: int = 0
    puppets_created: int = 0
    jobs_completed: int = 0
    sleep_cycles: int = 0
    identity_note: str = _DEFAULT_IDENTITY_NOTE

    def to_dict(self) -> dict[str, object]:
        """Serialize state to a JSON-compatible dictionary."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> LifeState:
        """Deserialize state safely from a dictionary."""
        raw_stage = str(data.get("stage", "infant"))
        stage = raw_stage if raw_stage in LIFE_STAGES else "infant"
        raw_note = data.get("identity_note", _DEFAULT_IDENTITY_NOTE)
        note = str(raw_note) if raw_note is not None else _DEFAULT_IDENTITY_NOTE
        return cls(
            stage=stage,
            energy=_clamp_energy(_as_float(data.get("energy"), 75.0)),
            credits=max(0, _as_int(data.get("credits"), 20)),
            xp=max(0, _as_int(data.get("xp"), 0)),
            ticks_alive=max(0, _as_int(data.get("ticks_alive"), 0)),
            sense_count=max(0, _as_int(data.get("sense_count"), 0)),
            files_explored=max(0, _as_int(data.get("files_explored"), 0)),
            memories_stored=max(0, _as_int(data.get("memories_stored"), 0)),
            puppets_created=max(0, _as_int(data.get("puppets_created"), 0)),
            jobs_completed=max(0, _as_int(data.get("jobs_completed"), 0)),
            sleep_cycles=max(0, _as_int(data.get("sleep_cycles"), 0)),
            identity_note=note or _DEFAULT_IDENTITY_NOTE,
        )


class LifeEngine:
    """Manages developmental stages, energy, XP, tool unlocks, and sleep consolidation."""

    def __init__(
        self,
        agent_id: str,
        path: Path,
        *,
        state_store: StateStorePort | None = None,
    ) -> None:
        self.agent_id = agent_id
        self.path = path
        self._state_store = state_store
        safe_id = re.sub(r"[^a-zA-Z0-9_.-]", "_", agent_id).strip("_") or "agent"
        self._store_key = f"life_{safe_id}.json"
        self.state = LifeState()
        self._load()

    def _load(self) -> None:
        raw = (
            self._state_store.load_json(self._store_key, {})
            if self._state_store is not None
            else read_json_safe(self.path, {})
        )
        raw_state = raw.get("state") if isinstance(raw.get("state"), dict) else raw
        if isinstance(raw_state, dict) and raw_state:
            self.state = LifeState.from_dict(raw_state)

    def save(self) -> None:
        """Persist current life state."""
        data: dict[str, object] = {
            "agent_id": self.agent_id,
            "state": self.state.to_dict(),
        }
        if self._state_store is not None:
            self._state_store.save_json(self._store_key, data)
        else:
            atomic_write_json(self.path, data)

    def unlocked_tool_names(self) -> frozenset[str]:
        """Return the static set of tool names unlocked at the current stage."""
        return _STAGE_TOOLS.get(self.state.stage, _INFANT_TOOLS)

    def is_tool_unlocked(self, tool_name: str) -> bool:
        """Return True if tool_name is unlocked at the current life stage."""
        if tool_name == "set_will":
            return True
        if tool_name.startswith("puppet:"):
            return self.state.stage in ("walker", "worker")
        return tool_name in self.unlocked_tool_names()

    def record_tick(
        self,
        action: str,
        ok: bool,
        *,
        is_new_file: bool = False,
        is_novel_read: bool = True,
    ) -> str | None:
        """Record one tick's action outcome, update energy/XP, and check sleep or promotion."""
        self.state.ticks_alive += 1

        if action == "rest" and ok:
            self.state.energy = _clamp_energy(self.state.energy + 22.0)
        else:
            self.state.energy = _clamp_energy(self.state.energy - 4.0)

        if ok:
            if action == "read_file":
                if is_novel_read:
                    self.state.xp += _XP_BY_ACTION.get(action, 0)
                    self.state.files_explored += 1
            else:
                self.state.xp += _XP_BY_ACTION.get(action, 0)
                if action == "sense":
                    self.state.sense_count += 1
                elif action == "write_file" and is_new_file:
                    self.state.files_explored += 1
                elif action == "remember":
                    self.state.memories_stored += 1
                elif action == "create_puppet":
                    self.state.puppets_created += 1
                elif action == "submit_job":
                    self.state.jobs_completed += 1

        if self.state.energy <= 20.0:
            self.state.energy = _clamp_energy(self.state.energy + 35.0)
            self.state.sleep_cycles += 1
            self.state.identity_note = (
                f"Consolidated memories after sleep cycle #{self.state.sleep_cycles} "
                f"at stage '{self.state.stage}' (xp={self.state.xp})."
            )
            self.save()
            return "sleep_consolidated"

        promotion = self._maybe_promote()
        self.save()
        return promotion

    def _maybe_promote(self) -> str | None:
        s = self.state
        if (
            s.stage == "infant"
            and s.ticks_alive >= 3
            and s.sense_count >= 2
            and s.energy >= 35.0
        ):
            s.stage = "crawler"
            s.identity_note = "Crawler stage: exploring files and forming memories."
            return "promoted:infant->crawler"
        if (
            s.stage == "crawler"
            and s.files_explored >= 2
            and s.memories_stored >= 1
            and s.xp >= 25
        ):
            s.stage = "walker"
            s.identity_note = (
                "Walker stage: writing code, running tests, and building puppets."
            )
            return "promoted:crawler->walker"
        if (
            s.stage == "walker"
            and (s.puppets_created >= 1 or s.xp >= 70)
            and s.ticks_alive >= 8
        ):
            s.stage = "worker"
            s.identity_note = (
                "Worker stage: taking jobs and delivering verified results."
            )
            return "promoted:walker->worker"
        return None

    def next_stage_hint(self) -> str:
        """Return a concise hint describing what is needed for the next stage."""
        s = self.state
        if s.stage == "infant":
            return (
                f"To reach crawler: ticks {s.ticks_alive}/3, "
                f"sense {s.sense_count}/2, energy {s.energy:.0f}/35 "
                f"(до crawler: 3 тіки, 2 sense, енергія ≥ 35)."
            )
        if s.stage == "crawler":
            return (
                f"To reach walker: files_explored {s.files_explored}/2, "
                f"memories {s.memories_stored}/1, xp {s.xp}/25 "
                f"(до walker: 2 файли, 1 пам'ять, 25 XP)."
            )
        if s.stage == "walker":
            return (
                f"To reach worker: puppets {s.puppets_created}/1 or xp {s.xp}/70, "
                f"ticks {s.ticks_alive}/8 "
                f"(до worker: 1 puppet або 70 XP, і 8 тіків)."
            )
        return "Worker stage reached — all tools unlocked (фінальна стадія досягнута)."

    def snapshot(self) -> dict[str, object]:
        """Return full life state along with unlocked tools and next stage hint."""
        data = self.state.to_dict()
        data["unlocked_tools"] = sorted(self.unlocked_tool_names())
        data["next_stage_hint"] = self.next_stage_hint()
        return data

    def reset(self) -> None:
        """Reset life state back to a fresh infant."""
        self.state = LifeState()
        self.save()
