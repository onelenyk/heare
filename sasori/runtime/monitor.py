"""The monitor loop — deterministic oversight of the actor loop.

The actor loop acts on the world (plan/guard/exec). The monitor loop watches
the actor and manages the agent's internal state: coherence from ground-truth
compile checks and the volition gate. This is DETERMINISTIC and cheap, so it
can run every monitor tick.

The rare deep reflection ("why am I stuck?") stays LLM — that is
`loop.run_operational_reflection`, called sparingly, not here. This is the
hybrid: deterministic oversight often, LLM reflection rarely.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from sasori.core.proactive import Environment, ProactiveAgent

VerdictKind = Literal["risk", "context", "urge"]
MasterPhase = Literal["dialogue", "busy", "idle"]

# Priority order when selecting at most one [inner] injection per Master turn.
_KIND_PRIORITY: dict[VerdictKind, int] = {"risk": 0, "context": 1, "urge": 2}


def _count_invalid_py_files(workspace_dir: Path | None) -> int:
    """Count .py files in the workspace that no longer compile.

    This is ground truth, independent of pytest (which only collects test_*.py):
    a broken non-test file still hurts coherence, and the agent should feel it.
    """
    if not isinstance(workspace_dir, Path) or not workspace_dir.is_dir():
        return 0
    invalid = 0
    for p in workspace_dir.rglob("*.py"):
        if "__pycache__" in p.parts or p.name.startswith("."):
            continue
        try:
            src = p.read_text(encoding="utf-8")
            compile(src, str(p), "exec")
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            invalid += 1
    return invalid


@dataclass(frozen=True)
class LoopVerdict:
    """Qualitative verdict from a background spectrum or responsibility loop.

    Replaces scalar `urgency` gating: a loop either stays SILENT (empty element
    in the Master append-only stream) or emits a typed SPEAK signal with an
    optional state-slice patch.
    """

    origin: str
    speak: bool = False
    kind: VerdictKind = "context"
    text: str = ""
    patch: dict[str, object] | None = None
    based_on_epoch: int = 0
    cause_event_id: str = ""

    @classmethod
    def silent(
        cls,
        origin: str,
        *,
        based_on_epoch: int = 0,
        patch: dict[str, object] | None = None,
    ) -> LoopVerdict:
        return cls(origin=origin, speak=False, patch=patch, based_on_epoch=based_on_epoch)

    @classmethod
    def emit(
        cls,
        origin: str,
        kind: VerdictKind,
        text: str,
        *,
        patch: dict[str, object] | None = None,
        based_on_epoch: int = 0,
        cause_event_id: str = "",
    ) -> LoopVerdict:
        return cls(
            origin=origin,
            speak=True,
            kind=kind,
            text=text.strip(),
            patch=patch,
            based_on_epoch=based_on_epoch,
            cause_event_id=cause_event_id,
        )


class LoopVerdictSchema(BaseModel):
    """Pydantic schema for LLM spectra (`with_structured_output`).

    `verdict` is intentionally the first field (First-Token Commitment) so the
    model commits to SILENT before generating any justification text.
    """

    verdict: Literal["SILENT", "SIGNAL"] = Field(
        default="SILENT",
        description="SILENT unless novel, urgent right now, and high-confidence.",
    )
    kind: VerdictKind = Field(
        default="context",
        description="Nature of the signal when verdict is SIGNAL.",
    )
    text: str = Field(
        default="",
        description="1-3 concise telegraph sentences when verdict is SIGNAL; empty when SILENT.",
    )

    def to_verdict(
        self,
        origin: str,
        *,
        based_on_epoch: int = 0,
        cause_event_id: str = "",
        patch: dict[str, object] | None = None,
    ) -> LoopVerdict:
        """Convert LLM structured output into a MergeGate-ready LoopVerdict."""
        if self.verdict == "SILENT" or not self.text.strip():
            return LoopVerdict.silent(origin, based_on_epoch=based_on_epoch, patch=patch)
        return LoopVerdict.emit(
            origin,
            self.kind,
            self.text,
            patch=patch,
            based_on_epoch=based_on_epoch,
            cause_event_id=cause_event_id,
        )


@dataclass(frozen=True)
class MergeDecision:
    """Result of passing a LoopVerdict through the qualitative MergeGate."""

    admitted: bool
    reason: str
    origin: str
    kind: VerdictKind
    text: str = ""
    patch: dict[str, object] | None = None


@dataclass
class MergeGate:
    """Qualitative, epoch-aware gate between background loops and Master.

    Enforces:
    - SILENT = empty element (no token added to Master's append-only tail).
    - Stale-epoch rejection (TOCTOU protection across turns / Rollover).
    - Causal Echo Chamber guard (a loop cannot trigger on its own [inner]).
    - Phase filtering (dialogue / busy / idle) without scalar urgency.
    - Single TTL-bounded urge slot + idle_cooldown to prevent spam in silence.
    """

    epoch: int = 0
    idle_state: Literal["open", "cooldown"] = "open"
    urge_slot: LoopVerdict | None = None
    urge_expires_at: float = 0.0
    pending_decisions: list[MergeDecision] = field(default_factory=list)
    _emitted_causes: dict[str, tuple[int, str]] = field(default_factory=dict)

    def advance_epoch(self, *, new_user_turn: bool = False) -> int:
        """Move to the next Master epoch; a user turn reopens idle outreach."""
        self.epoch += 1
        if new_user_turn:
            self.idle_state = "open"
        return self.epoch

    def record_emitted_event(self, origin: str, event_id: str) -> None:
        """Remember the chronicle event_id emitted by `origin` in this epoch."""
        if event_id:
            self._emitted_causes[origin] = (self.epoch, event_id)

    def _is_echo(self, verdict: LoopVerdict) -> bool:
        if not verdict.cause_event_id:
            return False
        recorded = self._emitted_causes.get(verdict.origin)
        return recorded == (self.epoch, verdict.cause_event_id)

    def admit(
        self,
        verdict: LoopVerdict,
        *,
        phase: MasterPhase,
        now: float | None = None,
        urge_ttl_s: float = 300.0,
    ) -> MergeDecision:
        """Decide whether `verdict` enters Master's [inner] stream right now."""
        ts = time.monotonic() if now is None else now
        if not verdict.speak or not verdict.text:
            return MergeDecision(
                admitted=False,
                reason="silent",
                origin=verdict.origin,
                kind=verdict.kind,
                patch=verdict.patch,
            )
        if verdict.based_on_epoch != self.epoch:
            return MergeDecision(
                admitted=False,
                reason="stale_epoch",
                origin=verdict.origin,
                kind=verdict.kind,
            )
        if self._is_echo(verdict):
            return MergeDecision(
                admitted=False,
                reason="echo_chamber",
                origin=verdict.origin,
                kind=verdict.kind,
            )

        if verdict.kind == "risk":
            decision = MergeDecision(
                admitted=True,
                reason="admitted_risk",
                origin=verdict.origin,
                kind="risk",
                text=verdict.text,
                patch=verdict.patch,
            )
            self.pending_decisions.append(decision)
            return decision

        if phase == "busy":
            if verdict.kind == "urge":
                self.urge_slot = verdict
                self.urge_expires_at = ts + urge_ttl_s
            return MergeDecision(
                admitted=False,
                reason="deferred_busy",
                origin=verdict.origin,
                kind=verdict.kind,
                patch=verdict.patch,
            )

        if phase == "dialogue":
            if verdict.kind == "context":
                decision = MergeDecision(
                    admitted=True,
                    reason="admitted_context",
                    origin=verdict.origin,
                    kind="context",
                    text=verdict.text,
                    patch=verdict.patch,
                )
                self.pending_decisions.append(decision)
                return decision
            self.urge_slot = verdict
            self.urge_expires_at = ts + urge_ttl_s
            return MergeDecision(
                admitted=False,
                reason="deferred_to_urge_slot",
                origin=verdict.origin,
                kind="urge",
                patch=verdict.patch,
            )

        # phase == "idle"
        if self.idle_state == "cooldown":
            return MergeDecision(
                admitted=False,
                reason="idle_cooldown",
                origin=verdict.origin,
                kind=verdict.kind,
                patch=verdict.patch,
            )
        if verdict.kind == "urge":
            self.idle_state = "cooldown"
        decision = MergeDecision(
            admitted=True,
            reason=f"admitted_{verdict.kind}",
            origin=verdict.origin,
            kind=verdict.kind,
            text=verdict.text,
            patch=verdict.patch,
        )
        self.pending_decisions.append(decision)
        return decision

    def flush_urge_slot(
        self, *, phase: MasterPhase, now: float | None = None
    ) -> MergeDecision | None:
        """Promote the buffered urge when Master enters open idle, or drop if expired."""
        if self.urge_slot is None:
            return None
        ts = time.monotonic() if now is None else now
        slot = self.urge_slot
        if ts > self.urge_expires_at or slot.based_on_epoch != self.epoch:
            self.urge_slot = None
            return None
        if phase != "idle" or self.idle_state == "cooldown":
            return None
        self.urge_slot = None
        self.idle_state = "cooldown"
        decision = MergeDecision(
            admitted=True,
            reason="admitted_urge",
            origin=slot.origin,
            kind="urge",
            text=slot.text,
            patch=slot.patch,
        )
        self.pending_decisions.append(decision)
        return decision

    def drain_inner(self) -> str | None:
        """Consume queued admitted decisions and return at most one [inner] block."""
        if not self.pending_decisions:
            return None
        items = list(self.pending_decisions)
        self.pending_decisions.clear()
        return self.format_inner(items)

    @staticmethod
    def format_inner(decisions: list[MergeDecision]) -> str | None:
        """Select at most one [inner] message per turn (risk > context > urge)."""
        admitted = [d for d in decisions if d.admitted and d.text]
        if not admitted:
            return None
        winner = min(admitted, key=lambda d: _KIND_PRIORITY[d.kind])
        return (
            f"[inner source={winner.origin} kind={winner.kind}]\n"
            f"fact: {winner.text}\n"
            f"[/inner]"
        )


def compute_monitor_inputs(
    agent: ProactiveAgent,
    env: Environment,
    *,
    api_key_present: bool,
) -> dict[str, object]:
    """Derive the monitor tick's inputs from a fresh observation of the world.

    Single source of truth for the numbers the monitor feeds on (coherence
    inputs + budget vitality). The actor loop no longer computes these inline;
    the parallel monitor loop calls this once per monitor tick.
    """
    obs = env.observe(agent.agent_id)
    file_names = [str(f) for f in obs.get("files")] if isinstance(obs.get("files"), list) else []
    dirty_count = sum(1 for fn in file_names if fn.startswith(('"', "'")) or " " in fn)
    tests_healthy = bool(obs.get("tests_passed", True))
    active_job = obs.get("active_job") or obs.get("active_challenge")
    avail_jobs = obs.get("available_jobs") or obs.get("open_challenges")
    first_avail = (
        str(avail_jobs[0].get("id", ""))
        if isinstance(avail_jobs, list) and avail_jobs and isinstance(avail_jobs[0], dict)
        else ""
    )
    if isinstance(active_job, dict) and active_job.get("family"):
        active_family = str(active_job["family"])
    elif isinstance(active_job, dict) or first_avail:
        active_family = "simple_contract"
    else:
        active_family = "self_build"

    llm_cap = max(0.0001, agent.core.budget.fast_cap_usd + agent.core.budget.slow_cap_usd)
    llm_rem = max(0.0, agent.core.budget.remaining("fast") + agent.core.budget.remaining("slow"))
    budget_ratio = (llm_rem / llm_cap) if api_key_present else 1.0

    return {
        "budget_ratio": budget_ratio,
        "tests_healthy": tests_healthy,
        "dirty_files_count": dirty_count,
        "known_files_count": len(agent.world_model.files),
        "total_files_count": len(file_names),
        "active_family": active_family,
    }


class MonitorLoop:
    """Deterministic overseer. One `run_tick` is one oversight pass."""

    def run_tick(
        self,
        agent: ProactiveAgent,
        env: Environment,
        *,
        budget_ratio: float,
        tests_healthy: bool,
        dirty_files_count: int,
        known_files_count: int,
        total_files_count: int,
        active_family: str = "general",
        gate: MergeGate | None = None,
        phase: MasterPhase = "dialogue",
    ) -> dict[str, object]:
        """One deterministic oversight pass: ground-truth coherence + LoopVerdict.

        Updates `agent.umwelt` with real file/test facts and emits a qualitative
        `LoopVerdict` (`risk` when files fail to compile or tests break, else `SILENT`).
        """
        raw_ws = getattr(env, "workspace_dir", None)
        if raw_ws is None:
            raw_ws = getattr(getattr(env, "dev_env", None), "workspace_dir", None)
        workspace_dir = raw_ws if isinstance(raw_ws, Path) else None

        invalid_files = _count_invalid_py_files(workspace_dir)

        intero = agent.umwelt.update_interoception(
            budget_ratio=budget_ratio,
            channel_ok=True,
            tests_healthy=tests_healthy,
            dirty_files_count=dirty_files_count,
            known_files_count=known_files_count,
            total_files_count=total_files_count,
            active_family=active_family,
            has_user_msg=bool(agent.pending_user_message.strip()),
            invalid_files_count=invalid_files,
        )
        coherence = float(intero.get("coherence", 1.0))
        patch: dict[str, object] = {
            "invalid_files": invalid_files,
            "coherence": coherence,
            "volition_gate_open": bool(agent.umwelt.will.volition_gate_open),
        }
        epoch = gate.epoch if gate is not None else 0
        if invalid_files > 0 or not tests_healthy:
            verdict = LoopVerdict.emit(
                "monitor",
                "risk",
                f"invalid_files={invalid_files}; tests_healthy={tests_healthy}; coherence={coherence:.2f}",
                patch=patch,
                based_on_epoch=epoch,
            )
        else:
            verdict = LoopVerdict.silent("monitor", based_on_epoch=epoch, patch=patch)

        decision = gate.admit(verdict, phase=phase) if gate is not None else None
        return {
            **patch,
            "source": "monitor",
            "speak": verdict.speak,
            "kind": verdict.kind,
            "admitted": decision.admitted if decision is not None else verdict.speak,
        }


class CriticLoop:
    """The critic loop: rare, qualitative reflection through MergeGate.

    Unlike the monitor (deterministic ground truth), the critic stays SILENT
    when calm and emits a SPEAK verdict (`risk` on failures/exhaustion,
    `context` on episode completion) without scalar urgency thresholds.
    """

    def propose(
        self,
        agent: ProactiveAgent,
        env: Environment,
        *,
        epoch: int = 0,
        cause_event_id: str = "",
    ) -> LoopVerdict:
        """Evaluate trajectory health without side effects."""
        failed = int(getattr(agent, "failed_actions", 0))
        exhausted = int(getattr(agent, "exhausted_count", 0))
        done = bool(env.is_done())
        patch: dict[str, object] = {
            "failed_actions": failed,
            "exhausted": exhausted,
            "done": done,
        }
        if failed > 0 or exhausted >= 2:
            return LoopVerdict.emit(
                "critic",
                "risk",
                f"failed_actions={failed}; exhausted={exhausted}; reassess approach",
                patch=patch,
                based_on_epoch=epoch,
                cause_event_id=cause_event_id,
            )
        if done:
            return LoopVerdict.emit(
                "critic",
                "context",
                "episode completed; lessons ready for consolidation",
                patch=patch,
                based_on_epoch=epoch,
                cause_event_id=cause_event_id,
            )
        return LoopVerdict.silent("critic", based_on_epoch=epoch, patch=patch)

    def commit(
        self, agent: ProactiveAgent, env: Environment, verdict: LoopVerdict
    ) -> dict[str, object]:
        """Apply the critic's reflection to the shared state (lessons + rules)."""
        return agent.reflect_episode(env)

    def run_tick(
        self,
        agent: ProactiveAgent,
        env: Environment,
        *,
        gate: MergeGate | None = None,
        phase: MasterPhase = "idle",
    ) -> dict[str, object] | None:
        """One critic pass: propose -> MergeGate -> commit. None when SILENT or gated out."""
        active_gate = gate if gate is not None else MergeGate()
        verdict = self.propose(agent, env, epoch=active_gate.epoch)
        decision = active_gate.admit(verdict, phase=phase)
        if not decision.admitted:
            return None
        return self.commit(agent, env, verdict)


@dataclass
class ResponsibilitySlices:
    """Factorized state S_self x S_rel x S_world with optimistic CAS revisions."""

    self_slice: dict[str, object] = field(
        default_factory=lambda: {"voice_exemplars": [], "will_mode": "", "will_commitment": ""}
    )
    rel_slice: dict[str, object] = field(
        default_factory=lambda: {"live_quotes": [], "open_loops": []}
    )
    world_slice: dict[str, object] = field(
        default_factory=lambda: {"recent_outcomes": [], "known_files": 0}
    )
    revs: dict[str, int] = field(
        default_factory=lambda: {"self": 0, "rel": 0, "world": 0}
    )

    def apply_patch(
        self, factor: Literal["self", "rel", "world"], patch: dict[str, object], *, expected_rev: int
    ) -> bool:
        """Commit `patch` only if `expected_rev` matches current slice revision (CAS)."""
        current = self.revs.get(factor, 0)
        if expected_rev != current:
            return False
        target = (
            self.self_slice
            if factor == "self"
            else (self.rel_slice if factor == "rel" else self.world_slice)
        )
        target.update(patch)
        self.revs[factor] = current + 1
        return True


class ResponsibilityLoop:
    """Slow loop updating S_self, S_rel, and S_world without mutating Master history."""

    def __init__(self, slices: ResponsibilitySlices | None = None) -> None:
        self.slices = slices or ResponsibilitySlices()

    def run_tick(
        self,
        agent: ProactiveAgent,
        *,
        gate: MergeGate | None = None,
        recent_user_text: str = "",
        phase: MasterPhase = "idle",
    ) -> list[LoopVerdict]:
        """Refresh orthogonal responsibility slices and emit SILENT/SPEAK verdicts."""
        epoch = gate.epoch if gate is not None else 0
        verdicts: list[LoopVerdict] = []

        # 1. Self slice: preserve verbatim voice_exemplars and current will.
        exemplars = list(getattr(agent, "recent_says", []))[-5:]
        will = agent.umwelt.will
        self_patch: dict[str, object] = {
            "voice_exemplars": exemplars,
            "will_mode": will.mode,
            "will_commitment": will.commitment,
        }
        if self_patch != {
            "voice_exemplars": self.slices.self_slice.get("voice_exemplars", []),
            "will_mode": self.slices.self_slice.get("will_mode", ""),
            "will_commitment": self.slices.self_slice.get("will_commitment", ""),
        }:
            self.slices.apply_patch("self", self_patch, expected_rev=self.slices.revs["self"])
        verdicts.append(LoopVerdict.silent("self", based_on_epoch=epoch, patch=self_patch))

        # 2. Relationship slice: capture verbatim user quotes («…»).
        quotes = list(self.slices.rel_slice.get("live_quotes", []))  # type: ignore[arg-type]
        clean_user = recent_user_text.strip()
        if clean_user and clean_user not in quotes:
            quotes = [*quotes, clean_user][-4:]
            rel_patch: dict[str, object] = {"live_quotes": quotes}
            self.slices.apply_patch("rel", rel_patch, expected_rev=self.slices.revs["rel"])
            verdicts.append(
                LoopVerdict.emit(
                    "rel",
                    "context",
                    f"person_quote=«{clean_user[:120]}»",
                    patch=rel_patch,
                    based_on_epoch=epoch,
                )
            )
        else:
            verdicts.append(LoopVerdict.silent("rel", based_on_epoch=epoch))

        # 3. World slice: track known files count.
        known_files = len(agent.world_model.files)
        world_patch: dict[str, object] = {"known_files": known_files}
        if known_files != self.slices.world_slice.get("known_files", 0):
            self.slices.apply_patch("world", world_patch, expected_rev=self.slices.revs["world"])
        verdicts.append(LoopVerdict.silent("world", based_on_epoch=epoch, patch=world_patch))

        if gate is not None:
            for v in verdicts:
                gate.admit(v, phase=phase)
        return verdicts
