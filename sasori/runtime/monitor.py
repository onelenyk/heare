"""The monitor loop — deterministic oversight of the actor loop.

The actor loop acts on the world (plan/guard/exec). The monitor loop watches
the actor and manages the agent's internal state: coherence from ground-truth
compile checks, the volition gate, and (eventually) memory consolidation. This
is all DETERMINISTIC and cheap, so it can run every monitor tick.

The rare deep reflection ("why am I stuck?") stays LLM — that is
`loop.run_operational_reflection`, called sparingly, not here. This is the
hybrid: deterministic oversight often, LLM reflection rarely.
"""

from __future__ import annotations

import asyncio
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


class MonitorLoop:
    """Deterministic overseer; runs slower than the actor loop.

    `period_s` is the time between monitor ticks. The monitor never blocks the
    actor: it reads the world (files on disk, the journal) and writes the
    agent's internal state (coherence, will), which the actor reads on its next
    step.
    """

    def __init__(self, period_s: float = 5.0) -> None:
        self.period_s = period_s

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

        return {
            "invalid_files": invalid_files,
            "coherence": intero.get("coherence", 1.0),
            "volition_gate_open": bool(agent.umwelt.will.volition_gate_open),
        }

    async def run_forever(
        self,
        agent: ProactiveAgent,
        env: Environment,
        *,
        collect: object,
    ) -> None:
        """Run the monitor forever, one tick per `period_s`.

        `collect` is a callable returning the kwargs for `run_tick` (budget_ratio,
        tests_healthy, dirty_files_count, known_files_count, total_files_count,
        active_family). It is resolved fresh each tick so the monitor sees the
        current world, not a stale snapshot.
        """
        if not callable(collect):
            raise TypeError("collect must be a callable returning run_tick kwargs")
        while True:
            kwargs = collect()
            if isinstance(kwargs, dict):
                await asyncio.to_thread(self.run_tick, agent, env, **kwargs)
            await asyncio.sleep(self.period_s)
