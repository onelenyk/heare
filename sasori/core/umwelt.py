"""Digital Umwelt, Universal Modes, Skill Competence, and Volition engine (Pure Core)."""

from __future__ import annotations

import math
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from sasori.core.ports import StateStorePort
from sasori.core.state import atomic_write_json, read_json_safe

UNIVERSAL_MODES: tuple[str, ...] = (
    "EXPLORE",
    "BUILD",
    "STABILIZE",
    "CONNECT",
    "STILLNESS",
)
VALID_THREAD_STATUSES: frozenset[str] = frozenset({"active", "paused", "completed", "declined"})
MAX_THREADS = 8
TEMPERAMENT_SIMPLEX_SUM = 2.4
TEMPERAMENT_MIN = 0.15
TEMPERAMENT_MAX = 0.95
TEMPERAMENT_BASELINE: tuple[float, float, float, float] = (0.65, 0.55, 0.70, 0.50)
# A stuck read-only investigation streak is a felt pressure, not a command:
# repeated read-only steps lower coherence until the agent feels the need to
# conclude (STABILIZE/CONNECT pressure rises) and the Volition Gate opens.
READ_ONLY_INVESTIGATION_ACTIONS: frozenset[str] = frozenset(
    {"read_file", "search_code", "list_files", "inspect_habitat", "read_journal", "status"}
)
MUTATING_ACTIONS: frozenset[str] = frozenset(
    {
        "write_file",
        "write_patch",
        "run_tests",
        "run_script",
        "create_puppet",
        "delegate",
        "submit_job",
        "complete_challenge",
        "record_journal",
        "set_will",
    }
)
INVESTIGATION_STREAK_THRESHOLD = 4
INVESTIGATION_COHERENCE_PENALTY = 0.10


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
class Interoception:
    """Five physically measurable digital-body sensations (pressure, not commands)."""

    vitality: float = 1.0
    coherence: float = 1.0
    uncertainty: float = 0.5
    learning_progress: float = 0.6
    surprise: float = 0.0

    def __post_init__(self) -> None:
        self.clamp()

    def clamp(self) -> None:
        self.vitality = _clamp01(self.vitality)
        self.coherence = _clamp01(self.coherence)
        self.uncertainty = _clamp01(self.uncertainty)
        self.learning_progress = _clamp01(self.learning_progress)
        self.surprise = _clamp01(self.surprise)

    def to_dict(self) -> dict[str, float]:
        return {
            "vitality": self.vitality,
            "coherence": self.coherence,
            "uncertainty": self.uncertainty,
            "learning_progress": self.learning_progress,
            "surprise": self.surprise,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Interoception:
        return cls(
            vitality=_as_float(data.get("vitality"), 1.0),
            coherence=_as_float(data.get("coherence"), 1.0),
            uncertainty=_as_float(data.get("uncertainty"), 0.5),
            learning_progress=_as_float(data.get("learning_progress"), 0.6),
            surprise=_as_float(data.get("surprise"), 0.0),
        )


def _project_bounded_simplex(
    values: list[float],
    target_sum: float = TEMPERAMENT_SIMPLEX_SUM,
    lo: float = TEMPERAMENT_MIN,
    hi: float = TEMPERAMENT_MAX,
) -> list[float]:
    """Project vector onto {x in [lo, hi]^n : sum(x) == target_sum} via exact bisection."""
    low_shift = min(values) - hi - 1.0
    high_shift = max(values) - lo + 1.0
    for _ in range(40):
        mid = 0.5 * (low_shift + high_shift)
        s = sum(max(lo, min(hi, v - mid)) for v in values)
        if s > target_sum:
            low_shift = mid
        else:
            high_shift = mid
    shift = 0.5 * (low_shift + high_shift)
    return [round(max(lo, min(hi, v - shift)), 4) for v in values]


@dataclass
class TemperamentProfile:
    """Homeostatic disposition vector on a bounded simplex with Ornstein-Uhlenbeck relaxation."""

    epistemic: float = 0.65
    order: float = 0.55
    ambition: float = 0.70
    social: float = 0.50

    def __post_init__(self) -> None:
        self.clamp()

    def clamp(self) -> None:
        proj = _project_bounded_simplex(
            [self.epistemic, self.order, self.ambition, self.social]
        )
        self.epistemic, self.order, self.ambition, self.social = proj

    def adapt(
        self,
        *,
        d_epistemic: float = 0.0,
        d_order: float = 0.0,
        d_ambition: float = 0.0,
        d_social: float = 0.0,
        relaxation: float = 0.02,
    ) -> None:
        """Apply experience delta + Ornstein-Uhlenbeck pull toward baseline, then project to simplex."""
        b_e, b_o, b_a, b_s = TEMPERAMENT_BASELINE
        self.epistemic += d_epistemic - relaxation * (self.epistemic - b_e)
        self.order += d_order - relaxation * (self.order - b_o)
        self.ambition += d_ambition - relaxation * (self.ambition - b_a)
        self.social += d_social - relaxation * (self.social - b_s)
        self.clamp()

    def to_dict(self) -> dict[str, float]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> TemperamentProfile:
        return cls(
            epistemic=_as_float(data.get("epistemic"), 0.65),
            order=_as_float(data.get("order"), 0.55),
            ambition=_as_float(data.get("ambition"), 0.70),
            social=_as_float(data.get("social"), 0.50),
        )


@dataclass
class SkillCompetence:
    """Tracks competence, Laplace expected success, and dual-EMA Learning Progress (temporal derivative)."""

    family: str
    attempts: int = 0
    successes: int = 0
    recent: list[bool] = field(default_factory=list)
    ema_fast: float = 0.5
    ema_slow: float = 0.5

    @property
    def success_rate(self) -> float:
        if self.attempts <= 0:
            return 0.0
        return round(self.successes / self.attempts, 3)

    @property
    def expected_success_prob(self) -> float:
        """Laplace-smoothed Beta(1, 1) posterior mean for Bayesian surprise calculation."""
        return (self.successes + 1.0) / (self.attempts + 2.0)

    @property
    def learning_progress(self) -> float:
        """True temporal derivative |ema_fast - ema_slow|: vanishes on any plateau (0%, 50%, 100%)."""
        if self.attempts < 2:
            return 0.8
        delta = abs(self.ema_fast - self.ema_slow)
        return round(max(0.05, min(1.0, 2.5 * delta)), 4)

    def bayesian_surprise(self, ok: bool) -> float:
        """Normalized Shannon information surprise: -log2(P(outcome | competence)) / 3.0."""
        p = max(0.02, min(0.98, self.expected_success_prob))
        prob = p if ok else (1.0 - p)
        bits = -math.log2(prob)
        return _clamp01(bits / 3.0)

    def record(self, ok: bool) -> None:
        val = 1.0 if ok else 0.0
        if self.attempts == 0:
            self.ema_fast = val
            self.ema_slow = val
        else:
            self.ema_fast = round(0.65 * self.ema_fast + 0.35 * val, 6)
            self.ema_slow = round(0.90 * self.ema_slow + 0.10 * val, 6)
        self.attempts += 1
        if ok:
            self.successes += 1
        self.recent = (self.recent + [bool(ok)])[-8:]

    def to_dict(self) -> dict[str, object]:
        return {
            "family": self.family,
            "attempts": self.attempts,
            "successes": self.successes,
            "recent": list(self.recent),
            "ema_fast": round(self.ema_fast, 4),
            "ema_slow": round(self.ema_slow, 4),
            "success_rate": self.success_rate,
            "learning_progress": self.learning_progress,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> SkillCompetence:
        raw_recent = data.get("recent")
        recent = [bool(x) for x in raw_recent][-8:] if isinstance(raw_recent, list) else []
        attempts = max(0, _as_int(data.get("attempts"), 0))
        successes = max(0, _as_int(data.get("successes"), 0))
        default_ema = (successes / attempts) if attempts > 0 else 0.5
        return cls(
            family=str(data.get("family", "general")),
            attempts=attempts,
            successes=successes,
            recent=recent,
            ema_fast=_as_float(data.get("ema_fast"), default_ema),
            ema_slow=_as_float(data.get("ema_slow"), default_ema),
        )


@dataclass
class TaskThread:
    """One concurrent multi-tasking thread held in working awareness."""

    id: str
    mode: str
    title: str
    status: str = "active"  # active | paused | completed | declined
    steps_taken: int = 0
    priority: float = 0.5

    def __post_init__(self) -> None:
        if self.mode not in UNIVERSAL_MODES:
            self.mode = "EXPLORE"
        if self.status not in VALID_THREAD_STATUSES:
            self.status = "active"
        self.steps_taken = max(0, int(self.steps_taken))
        self.priority = _clamp01(self.priority)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> TaskThread:
        return cls(
            id=str(data.get("id", f"thr_{int(time.time() * 1000) % 100000}")),
            mode=str(data.get("mode", "EXPLORE")).upper(),
            title=str(data.get("title", "")).strip(),
            status=str(data.get("status", "active")),
            steps_taken=_as_int(data.get("steps_taken"), 0),
            priority=_as_float(data.get("priority"), 0.5),
        )


@dataclass
class WillState:
    """Agent's own volitional commitment: chosen mode, rationale, resolve, and gate state."""

    mode: str = "EXPLORE"
    commitment: str = "Orient myself in this environment and decide my first meaningful direction."
    rationale: str = "Initial awakening: gather grounded perception before committing."
    resolve: float = 0.55
    active_thread_id: str = ""
    ticks_held: int = 0
    volition_gate_open: bool = True
    gate_reason: str = "initial_choice"
    hibernation_requested: bool = False

    def __post_init__(self) -> None:
        self.mode = self.mode.upper()
        if self.mode not in UNIVERSAL_MODES:
            self.mode = "EXPLORE"
        self.resolve = round(max(0.15, min(0.95, self.resolve)), 4)
        self.ticks_held = max(0, int(self.ticks_held))

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> WillState:
        return cls(
            mode=str(data.get("mode", "EXPLORE")).upper(),
            commitment=str(data.get("commitment", "")).strip()
            or "Orient myself in this environment.",
            rationale=str(data.get("rationale", "")).strip(),
            resolve=_as_float(data.get("resolve"), 0.55),
            active_thread_id=str(data.get("active_thread_id", "")),
            ticks_held=_as_int(data.get("ticks_held"), 0),
            volition_gate_open=bool(data.get("volition_gate_open", True)),
            gate_reason=str(data.get("gate_reason", "")),
            hibernation_requested=bool(data.get("hibernation_requested", False)),
        )


class UmweltEngine:
    """Persistent Digital Umwelt + Volition engine (Interoception pressure <-> Agent Will)."""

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
        self._store_key = f"umwelt_{safe_id}.json"
        self.interoception = Interoception()
        self.temperament = TemperamentProfile()
        self.will = WillState()
        self.competence: dict[str, SkillCompetence] = {}
        self.threads: list[TaskThread] = []
        self.open_questions: list[str] = []
        self._recent_channel_ok: list[bool] = []
        self._cycle_start_coherence: float = 1.0
        self._cycle_novel_steps: int = 0
        self._cycle_total_steps: int = 0
        self._cycle_cost_usd: float = 0.0
        self.zero_progress_gates: int = 0
        self.last_cycle_efficiency: float = 0.0
        self._investigation_streak: int = 0
        self._load()

    def _load(self) -> None:
        raw = (
            self._state_store.load_json(self._store_key, {})
            if self._state_store is not None
            else read_json_safe(self.path, {})
        )
        if not isinstance(raw, dict) or not raw:
            return
        if isinstance(raw.get("interoception"), dict):
            self.interoception = Interoception.from_dict(raw["interoception"])
        if isinstance(raw.get("temperament"), dict):
            self.temperament = TemperamentProfile.from_dict(raw["temperament"])
        if isinstance(raw.get("will"), dict):
            self.will = WillState.from_dict(raw["will"])
        raw_comp = raw.get("competence")
        if isinstance(raw_comp, dict):
            for fam, item in raw_comp.items():
                if isinstance(item, dict):
                    self.competence[str(fam)] = SkillCompetence.from_dict(item)
        raw_threads = raw.get("threads")
        if isinstance(raw_threads, list):
            self.threads = [
                TaskThread.from_dict(t)
                for t in raw_threads
                if isinstance(t, dict) and str(t.get("title", "")).strip()
            ][-MAX_THREADS:]
        raw_q = raw.get("open_questions")
        if isinstance(raw_q, list):
            self.open_questions = [str(q).strip() for q in raw_q if str(q).strip()][-6:]
        self.zero_progress_gates = max(0, _as_int(raw.get("zero_progress_gates"), 0))

    def save(self) -> None:
        data: dict[str, object] = {
            "agent_id": self.agent_id,
            "interoception": self.interoception.to_dict(),
            "temperament": self.temperament.to_dict(),
            "will": self.will.to_dict(),
            "competence": {k: v.to_dict() for k, v in self.competence.items()},
            "threads": [t.to_dict() for t in self.threads[-MAX_THREADS:]],
            "open_questions": list(self.open_questions[-6:]),
            "zero_progress_gates": self.zero_progress_gates,
        }
        if self._state_store is not None:
            self._state_store.save_json(self._store_key, data)
        else:
            atomic_write_json(self.path, data)

    def reset(self) -> None:
        self.interoception = Interoception()
        self.temperament = TemperamentProfile()
        self.will = WillState()
        self.competence.clear()
        self.threads.clear()
        self.open_questions.clear()
        self._recent_channel_ok.clear()
        self.zero_progress_gates = 0
        self._investigation_streak = 0
        self.save()

    def family_learning_progress(self, family: str) -> float:
        comp = self.competence.get(family)
        return comp.learning_progress if comp is not None else 0.8

    def update_interoception(
        self,
        *,
        budget_ratio: float,
        channel_ok: bool,
        tests_healthy: bool,
        dirty_files_count: int,
        known_files_count: int,
        total_files_count: int,
        active_family: str = "general",
        has_user_msg: bool = False,
        invalid_files_count: int = 0,
    ) -> dict[str, float]:
        """Compute the 5 physically grounded digital sensations and evaluate Volition Gate."""
        self._recent_channel_ok = (self._recent_channel_ok + [bool(channel_ok)])[-10:]
        channel_stability = (
            sum(1 for x in self._recent_channel_ok if x) / len(self._recent_channel_ok)
            if self._recent_channel_ok
            else 1.0
        )
        self.interoception.vitality = _clamp01(budget_ratio * (0.4 + 0.6 * channel_stability))

        coherence = 1.0
        if not tests_healthy:
            coherence -= 0.40
        if dirty_files_count > 0:
            coherence -= min(0.35, dirty_files_count * 0.15)
        # A fact from the world, not a self-report: .py files that no longer
        # compile. tests_healthy can stay green (pytest skips non-test files),
        # so this is the ground-truth check that keeps coherence honest.
        if invalid_files_count > 0:
            coherence -= min(0.50, invalid_files_count * 0.25)
        self.interoception.coherence = _clamp01(coherence)

        if total_files_count > 0:
            unknown_ratio = max(0.0, (total_files_count - known_files_count) / total_files_count)
        else:
            unknown_ratio = 0.5
        open_q_boost = min(0.30, len(self.open_questions) * 0.10)
        self.interoception.uncertainty = _clamp01(0.15 + 0.65 * unknown_ratio + open_q_boost)

        self.interoception.learning_progress = _clamp01(self.family_learning_progress(active_family))

        if has_user_msg:
            self.interoception.surprise = _clamp01(max(self.interoception.surprise, 0.75))

        self.evaluate_volition_gate(has_user_msg=has_user_msg)
        self.save()
        return self.interoception.to_dict()

    def mode_pressures(self) -> dict[str, float]:
        """Compute felt pressures for each universal mode (advisory signals, never commands)."""
        i = self.interoception
        t = self.temperament
        return {
            "EXPLORE": _clamp01(i.uncertainty * t.epistemic + (1.0 - i.learning_progress) * 0.25),
            "BUILD": _clamp01(i.vitality * 0.45 + i.learning_progress * t.ambition * 0.65),
            "STABILIZE": _clamp01((1.0 - i.coherence) * (0.55 + 0.45 * t.order) + i.surprise * 0.2),
            "CONNECT": _clamp01(i.surprise * 0.55 * t.social + (0.25 if self.open_questions else 0.0)),
            "STILLNESS": _clamp01(
                (1.0 - i.vitality) * 0.85
                + (0.25 if self.will.ticks_held >= 12 else 0.0)
            ),
        }

    def evaluate_volition_gate(self, *, has_user_msg: bool = False) -> bool:
        """Open Volition Gate when reality/pressure warrants a conscious decision by the agent."""
        if self.interoception.vitality <= 0.02:
            self.will.mode = "STILLNESS"
            self.will.commitment = "Enter hibernation: LLM compute vitality is depleted."
            self.will.rationale = "Physical vitality floor reached; pausing honestly instead of looping."
            self.will.hibernation_requested = True
            self.will.volition_gate_open = False
            self.will.gate_reason = "vitality_depleted"
            return False

        if self.zero_progress_gates >= 3 and not has_user_msg:
            self.will.mode = "STILLNESS"
            self.will.commitment = "Enter hibernation: consecutive cycles yielded zero new progress."
            self.will.rationale = "Entering honest stillness instead of burning budget on empty volition loops."
            self.will.hibernation_requested = True
            self.will.volition_gate_open = False
            self.will.gate_reason = "zero_progress_stillness"
            return False

        if self.will.mode == "STILLNESS" and self.will.hibernation_requested and not has_user_msg:
            self.will.volition_gate_open = False
            return False

        pressures = self.mode_pressures()
        strongest_mode, strongest_val = max(pressures.items(), key=lambda kv: kv[1])

        if has_user_msg:
            self.will.volition_gate_open = True
            self.will.gate_reason = "user_message"
        elif (
            (self.will.ticks_held >= 3 and self.interoception.surprise >= 0.5)
            or (self.will.ticks_held >= 2 and self.interoception.surprise >= 0.65)
        ):
            self.will.volition_gate_open = True
            self.will.gate_reason = f"high_surprise:{self.interoception.surprise:.2f}"
        elif (
            self.will.ticks_held >= 3
            and strongest_mode != self.will.mode
            and strongest_val > self.will.resolve
        ):
            self.will.volition_gate_open = True
            self.will.gate_reason = f"pressure_{strongest_mode}:{strongest_val:.2f}>{self.will.resolve:.2f}"
        elif self.will.ticks_held >= 10:
            self.will.volition_gate_open = True
            self.will.gate_reason = "periodic_reflection"
        else:
            self.will.volition_gate_open = False
            self.will.gate_reason = ""
        return self.will.volition_gate_open

    def commit_will(
        self,
        mode: str,
        commitment: str,
        rationale: str = "",
        resolve: float = 0.6,
        *,
        pause_heartbeat: bool = False,
    ) -> WillState:
        """Agent's own volitional act: adopt a mode, commitment, rationale, and resolve."""
        resolved_mode = mode.strip().upper()
        if resolved_mode not in UNIVERSAL_MODES:
            raise ValueError(f"Mode must be one of {UNIVERSAL_MODES}, got '{mode}'")
        clean_commit = " ".join(commitment.split()).strip()
        if not clean_commit:
            raise ValueError("Commitment must be non-empty")

        if resolved_mode == "STILLNESS" or self._cycle_novel_steps > 0:
            self.zero_progress_gates = 0
        elif self._cycle_total_steps > 0:
            self.zero_progress_gates += 1

        self.will.mode = resolved_mode
        self.will.commitment = clean_commit[:240]
        self.will.rationale = " ".join(rationale.split()).strip()[:240]
        self.will.resolve = round(max(0.2, min(0.95, float(resolve))), 4)
        self.will.ticks_held = 0
        self.will.volition_gate_open = False
        self.will.gate_reason = ""
        self.will.hibernation_requested = bool(pause_heartbeat and resolved_mode == "STILLNESS")
        # Acknowledge surprise consciously upon committing a new Will so it doesn't loop immediately.
        self.interoception.surprise = _clamp01(self.interoception.surprise * 0.45)
        # Close previous cycle efficiency metric and start fresh measurement window.
        self.last_cycle_efficiency = self.compute_cycle_efficiency()
        self._cycle_start_coherence = self.interoception.coherence
        self._cycle_novel_steps = 0
        self._cycle_total_steps = 0
        self._cycle_cost_usd = 0.0

        thread = self.upsert_thread(resolved_mode, clean_commit[:120], priority=self.will.resolve)
        self.will.active_thread_id = thread.id
        self.save()
        return self.will

    @staticmethod
    def _thread_jaccard(a: str, b: str) -> float:
        stop = {"the", "and", "for", "with", "to", "in", "of", "a", "an", "on", "or", "is"}
        ta = {w for w in re.findall(r"[a-z0-9_]+", a.lower()) if len(w) > 1 and w not in stop}
        tb = {w for w in re.findall(r"[a-z0-9_]+", b.lower()) if len(w) > 1 and w not in stop}
        if not ta or not tb:
            return 0.0
        return len(ta & tb) / len(ta | tb)

    def upsert_thread(self, mode: str, title: str, *, priority: float = 0.6) -> TaskThread:
        """Create, merge, or reactivate a concurrent multi-tasking thread without duplicates."""
        resolved_mode = mode.upper() if mode.upper() in UNIVERSAL_MODES else "EXPLORE"
        clean_title = title.strip()
        norm = clean_title.lower()
        for thr in self.threads:
            if thr.mode != resolved_mode:
                continue
            if thr.title.lower() == norm or (
                thr.status == "active" and self._thread_jaccard(thr.title, clean_title) >= 0.50
            ):
                thr.status = "active"
                if len(clean_title) > len(thr.title):
                    thr.title = clean_title
                thr.priority = _clamp01(max(thr.priority, priority))
                return thr
        # Keep at most 1 active thread per mode by pausing older active threads in the same mode.
        for thr in self.threads:
            if thr.mode == resolved_mode and thr.status == "active":
                thr.status = "paused"
        thr = TaskThread(
            id=f"thr_{resolved_mode.lower()}_{len(self.threads) + 1}_{int(time.time() * 1000) % 10000}",
            mode=resolved_mode,
            title=clean_title,
            priority=priority,
        )
        self.threads.append(thr)
        if len(self.threads) > MAX_THREADS:
            # Keep active threads first, trim oldest completed/declined/paused.
            active = [t for t in self.threads if t.status == "active"]
            other = [t for t in self.threads if t.status != "active"]
            keep_other = max(0, MAX_THREADS - len(active))
            self.threads = (other[-keep_other:] if keep_other else []) + active[-MAX_THREADS:]
        return thr

    def compute_cycle_efficiency(self) -> float:
        """Closed-loop objective J_cycle = LP + 0.5*novel_ratio + 0.5*d_coherence - 20*cost."""
        novel_ratio = (
            self._cycle_novel_steps / self._cycle_total_steps
            if self._cycle_total_steps > 0
            else 0.0
        )
        d_coh = self.interoception.coherence - self._cycle_start_coherence
        val = (
            self.interoception.learning_progress
            + 0.5 * novel_ratio
            + 0.5 * d_coh
            - 20.0 * self._cycle_cost_usd
        )
        return round(val, 4)

    def record_outcome(
        self,
        *,
        action: str,
        ok: bool,
        novelty: bool = True,
        task_family: str = "",
        completed_milestone: bool = False,
        step_cost_usd: float = 0.0,
    ) -> None:
        """Update Bayesian surprise, dual-EMA competence, simplex temperament, and cycle metrics."""
        self.will.ticks_held += 1
        self._cycle_total_steps += 1
        if novelty and action != "set_will":
            self._cycle_novel_steps += 1
            if ok:
                self.zero_progress_gates = 0
        self._cycle_cost_usd += max(0.0, float(step_cost_usd))

        comp: SkillCompetence | None = None
        if task_family:
            comp = self.competence.get(task_family)
            if comp is None:
                comp = SkillCompetence(family=task_family)
                self.competence[task_family] = comp

        # Bayesian surprise from Laplace competence posterior when available, else fallback.
        if comp is not None:
            obs_surprise = comp.bayesian_surprise(ok)
            if ok:
                self.interoception.surprise = _clamp01(
                    0.55 * self.interoception.surprise + 0.45 * obs_surprise
                )
            else:
                self.interoception.surprise = _clamp01(
                    max(self.interoception.surprise * 0.7 + 0.5 * obs_surprise, obs_surprise)
                )
        else:
            if not ok:
                self.interoception.surprise = _clamp01(self.interoception.surprise + 0.35)
            elif not novelty:
                self.interoception.surprise = _clamp01(self.interoception.surprise * 0.7)
            else:
                self.interoception.surprise = _clamp01(self.interoception.surprise * 0.55)

        if not ok:
            self.temperament.adapt(d_order=0.025, d_ambition=-0.01)
        elif not novelty:
            self.interoception.learning_progress = _clamp01(
                self.interoception.learning_progress - 0.06
            )
            self.temperament.adapt(d_epistemic=0.015)
        elif completed_milestone:
            self.temperament.adapt(d_ambition=0.025, d_epistemic=0.01)
        else:
            self.temperament.adapt()

        if comp is not None:
            comp.record(ok)
            self.interoception.learning_progress = comp.learning_progress

        if self.will.active_thread_id:
            for thr in self.threads:
                if thr.id == self.will.active_thread_id:
                    thr.steps_taken += 1
                    stabilize_done = ok and action == "run_tests" and thr.mode == "STABILIZE"
                    if ok and (completed_milestone or stabilize_done):
                        thr.status = "completed"
                        self.will.volition_gate_open = True
                        self.will.gate_reason = "thread_completed"
                    break

        self.interoception.clamp()
        self.save()

    def record_investigation_step(self, action: str) -> None:
        """Track consecutive read-only steps so a stuck investigation feels like pressure.

        A long streak of read-only steps (reading, searching, listing) without a
        mutating action or an expressed conclusion lowers coherence, which raises
        STABILIZE/CONNECT pressure. That pressure later opens the Volition Gate via
        the normal evaluate_volition_gate() path — it never forces a mode here.
        """
        if action in MUTATING_ACTIONS:
            self._investigation_streak = 0
            return
        if action not in READ_ONLY_INVESTIGATION_ACTIONS:
            return
        self._investigation_streak += 1
        if self._investigation_streak >= INVESTIGATION_STREAK_THRESHOLD:
            self.interoception.coherence = _clamp01(
                max(0.2, self.interoception.coherence - INVESTIGATION_COHERENCE_PENALTY)
            )
            self.save()

    def clear_investigation_streak(self) -> None:
        """An expressed conclusion (a `say`) ends the read-only investigation streak."""
        self._investigation_streak = 0

    def consolidate_stillness(self, summary_note: str) -> str:
        """Cognitive defragmentation during stillness/sleep: record open question and lower surprise."""
        self.interoception.surprise = _clamp01(self.interoception.surprise * 0.3)
        idea = (
            "Combine or refactor my existing modules/puppets into a cleaner reusable toolkit "
            "or run a new self-designed experiment."
        )
        if idea not in self.open_questions:
            self.open_questions = (self.open_questions + [idea])[-6:]
        self.save()
        return f"Stillness consolidation ({self.will.mode}): {summary_note}"

    def should_use_slow_lane(self, *, has_user_msg: bool = False) -> bool:
        """Active Inference routing: use slow lane on surprise, open Volition Gate, or user dialogue."""
        return (
            has_user_msg
            or self.interoception.surprise >= 0.4
            or self.will.volition_gate_open
        )

    def prompt_summary(self) -> str:
        """Compact English block describing felt sensations (pressure) and current Will."""
        i = self.interoception
        w = self.will
        pressures = self.mode_pressures()
        top_p = sorted(pressures.items(), key=lambda kv: -kv[1])[:2]
        pressure_str = ", ".join(f"{k}={v:.2f}" for k, v in top_p)
        lines = [
            (
                f"Digital Umwelt (sensations/pressures, NOT commands): "
                f"vitality={i.vitality:.2f}, coherence={i.coherence:.2f}, "
                f"uncertainty={i.uncertainty:.2f}, learning_progress={i.learning_progress:.2f}, "
                f"surprise={i.surprise:.2f} | strongest pressures: {pressure_str}."
            ),
            (
                f"Current Will: mode={w.mode} (resolve={w.resolve:.2f}, held={w.ticks_held} ticks) | "
                f"commitment='{w.commitment}'"
            ),
        ]
        active_threads = [t for t in self.threads if t.status == "active"]
        if active_threads:
            t_str = "; ".join(f"[{t.mode}] {t.title}" for t in active_threads[:4])
            lines.append(f"Active threads: {t_str}")
        if w.volition_gate_open:
            j_now = self.compute_cycle_efficiency()
            lines.append(
                f"Cycle efficiency J={j_now:+.2f} (prev={self.last_cycle_efficiency:+.2f}, "
                f"novel={self._cycle_novel_steps}/{max(1, self._cycle_total_steps)}, "
                f"cost=${self._cycle_cost_usd:.4f})."
            )
            lines.append(
                f"VOLITION GATE OPEN ({w.gate_reason}): You are free to keep your course OR call "
                "set_will(MODE::commitment::rationale::resolve) to consciously switch among "
                "EXPLORE, BUILD, STABILIZE, CONNECT, or STILLNESS (you may decline routine jobs "
                "if learning_progress is low and pursue your own project or question)."
            )
        return "\n".join(lines)

    def snapshot(self) -> dict[str, object]:
        return {
            "interoception": self.interoception.to_dict(),
            "temperament": self.temperament.to_dict(),
            "will": self.will.to_dict(),
            "pressures": self.mode_pressures(),
            "competence": {k: v.to_dict() for k, v in self.competence.items()},
            "threads": [t.to_dict() for t in self.threads],
            "open_questions": list(self.open_questions),
            "cycle_efficiency": self.compute_cycle_efficiency(),
        }
