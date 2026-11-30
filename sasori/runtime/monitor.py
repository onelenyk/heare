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

from dataclasses import dataclass
from pathlib import Path

from sasori.core.proactive import Environment, ProactiveAgent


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


@dataclass
class Candidate:
    """One loop's proposal to the shared state (a Global Workspace commit candidate).

    `source` names the loop; `urgency` (0..1) is how strongly this finding
    presses now. The attention gate will rank candidates by urgency and admit
    only the pressing ones; the monitor is the first loop to produce one.
    """

    source: str
    urgency: float
    payload: dict[str, object]


# Below this urgency a candidate is absorbed, not committed. The critic reflects
# only when failure/exhaustion pressure (or episode end) clears this bar.
CRITIC_COMMIT_THRESHOLD = 0.3


def should_commit(candidate: Candidate, *, threshold: float) -> bool:
    """Admit a candidate whose urgency clears the bar.

    This is the seam where the attention gate will live: today a static
    threshold, later the AttentionEngine's dynamic tact_threshold ranking
    candidates from multiple loops.
    """
    return candidate.urgency >= threshold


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
    ) -> dict[str, object]:
        """One deterministic oversight pass: ground-truth coherence + volition gate.

        Returns a report the caller (journal, UI) can consume; the side effect is
        that `agent.umwelt` now holds coherence and gate state reflecting real
        files on disk — facts from the world, not the agent's self-report.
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

        candidate = Candidate(
            source="monitor",
            urgency=round(1.0 - float(intero.get("coherence", 1.0)), 4),
            payload={
                "invalid_files": invalid_files,
                "coherence": intero.get("coherence", 1.0),
                "volition_gate_open": bool(agent.umwelt.will.volition_gate_open),
            },
        )
        return {**candidate.payload, "source": candidate.source, "urgency": candidate.urgency}


class CriticLoop:
    """The critic loop: rare, expensive reflection as a candidate through the gate.

    Unlike the monitor (deterministic ground truth), the critic reflects only
    when failure/exhaustion pressure clears the commit threshold, or the episode
    is done. Its commit is the agent's own reflection (`reflect_episode`), which
    writes lessons and playbook rules — never umwelt (that slice belongs to the
    monitor).
    """

    def propose(self, agent: ProactiveAgent, env: Environment) -> Candidate:
        """Compute failure pressure without side effects (pure candidate)."""
        failed = int(getattr(agent, "failed_actions", 0))
        exhausted = int(getattr(agent, "exhausted_count", 0))
        done = bool(env.is_done())
        urgency = 1.0 if done else min(1.0, failed * 0.35 + exhausted * 0.2)
        return Candidate(
            source="critic",
            urgency=round(urgency, 4),
            payload={"failed_actions": failed, "exhausted": exhausted, "done": done},
        )

    def commit(
        self, agent: ProactiveAgent, env: Environment, candidate: Candidate
    ) -> dict[str, object]:
        """Apply the critic's reflection to the shared state (lessons + rules)."""
        return agent.reflect_episode(env)

    def run_tick(
        self,
        agent: ProactiveAgent,
        env: Environment,
        *,
        threshold: float = CRITIC_COMMIT_THRESHOLD,
    ) -> dict[str, object] | None:
        """One critic pass: propose -> gate -> commit. None when gated out."""
        candidate = self.propose(agent, env)
        if not should_commit(candidate, threshold=threshold):
            return None
        return self.commit(agent, env, candidate)
