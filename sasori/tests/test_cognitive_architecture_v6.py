"""Regression tests for Sasori v6 cognitive architecture & living world invariants."""

from __future__ import annotations

from pathlib import Path

import pytest

from sasori.core.life import LifeEngine
from sasori.core.proactive import ProactiveAgent
from sasori.core.soul import MAX_INACTIVE_DESIRES, SoulEngine
from sasori.core.world_model import WorldKnowledge
from sasori.runtime.graph import (
    LangGraphAgentRunner,
    _detect_repeating_cycle,
    _select_budget_lane,
)
from sasori.sandbox.dev_sandbox import DevSandboxEnv
from sasori.sandbox.life_world import JOB_BOARD, LifeWorldEnv, _offline_life_planner


def test_world_knowledge_information_gain_and_intent(tmp_path: Path) -> None:
    wm = WorldKnowledge("agent-v6", tmp_path / "wm.json")
    assert wm.record_file_observation("calc.py", "def add(a, b):\n    return a + b\n", tick=1) is True
    # Identical content yields zero information gain
    assert wm.record_file_observation("calc.py", "def add(a, b):\n    return a + b\n", tick=2) is False
    assert wm.files["calc.py"].read_count == 2
    # Modified content yields fresh information gain
    assert wm.record_file_observation("calc.py", "def add(a, b):\n    return a + b + 0\n", tick=3) is True

    intent = wm.sync_intent(
        desire_kind="create",
        desire_label="Build helper",
        active_job_id="job_calc",
        active_job_title="Fix Calculator",
    )
    assert intent.target == "job_calc"
    wm.record_intent_step("submit_job", "", True)
    assert wm.active_intent is not None
    assert wm.active_intent.status == "completed"

    summary = wm.prompt_summary()
    assert "calc.py" in summary
    assert "defines add" in summary


def test_soul_homeostasis_bounds_desires_and_reacts_to_low_novelty(tmp_path: Path) -> None:
    soul = SoulEngine("agent-soul", tmp_path / "soul.json")
    start_boredom = soul.affect.boredom
    start_curiosity = soul.affect.curiosity

    # Repeated non-novel actions must increase boredom and never explode desires list
    for i in range(60):
        soul.observe_outcome("read_file", f"file_{i % 3}.py", True, "same", novelty=False)

    assert soul.affect.boredom > start_boredom
    assert soul.affect.curiosity < start_curiosity
    inactive = [d for d in soul.desires if d.status != "active"]
    assert len(inactive) <= MAX_INACTIVE_DESIRES
    assert len(soul.desires) <= MAX_INACTIVE_DESIRES + 5


def test_life_world_single_source_of_truth_and_dynamic_contracts(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    life_dir = tmp_path / "life"
    env = LifeWorldEnv(ws, life_dir=life_dir)

    # Promote to worker quickly for contract testing
    env.life.state.stage = "worker"
    env.life.state.energy = 60.0
    env.life.save()

    # 1. Rest adds +22 exactly once (not +44)
    ok, _ = env.execute("Sasori-Life", "rest", "")
    assert ok is True
    assert env.life.state.energy == 82.0

    # 2. Rest at full energy (>=95) is rejected cleanly
    env.life.state.energy = 96.0
    ok_full, msg_full = env.execute("Sasori-Life", "rest", "")
    assert ok_full is False
    assert "full" in msg_full.lower()

    # 3. Novel vs non-novel read_file XP/files_explored
    (ws / "sample.py").write_text("x = 1\n", encoding="utf-8")
    xp_before = env.life.state.xp
    explored_before = env.life.state.files_explored
    ok1, _ = env.execute("Sasori-Life", "read_file", "sample.py")
    assert ok1 is True
    assert env.life.state.xp == xp_before + 8
    assert env.life.state.files_explored == explored_before + 1

    # Second read of unchanged file grants 0 XP and 0 files_explored
    ok2, _ = env.execute("Sasori-Life", "read_file", "sample.py")
    assert ok2 is True
    assert env.life.state.xp == xp_before + 8
    assert env.life.state.files_explored == explored_before + 1

    # 4. Complete all 4 starter jobs -> jobs_completed increments by 1 each (not 2)
    env.completed_job_ids = [str(j["id"]) for j in JOB_BOARD[:-1]]
    env._save_world_state()
    ok_take, _ = env.execute("Sasori-Life", "take_job", "job_health")
    assert ok_take is True
    (ws / "health.py").write_text(
        "def summarize_status(checks):\n"
        "    failed = sorted(k for k, v in checks.items() if not v)\n"
        "    return {'status': 'ok' if not failed else 'degraded', 'passed': len(checks) - len(failed), 'failed': failed}\n",
        encoding="utf-8",
    )
    ok_sub, _ = env.execute("Sasori-Life", "submit_job", "")
    assert ok_sub is True
    assert env.life.state.jobs_completed == 1

    # 5. Persistence across restart + dynamic contract generation when starter board is cleared
    env2 = LifeWorldEnv(ws, life_dir=life_dir, preserve_existing=True)
    assert "job_health" in env2.completed_job_ids
    avail = env2.observe("Sasori-Life")["available_jobs"]
    assert isinstance(avail, list) and len(avail) >= 1
    assert str(avail[0]["id"]).startswith("contract_")

    # Offline planner claims the dynamic contract instead of looping sense()
    agent = ProactiveAgent("Sasori-Life", tmp_path / "capsule")
    _, act, arg = _offline_life_planner(env2.observe("Sasori-Life"), agent)
    assert act == "take_job"
    assert arg.startswith("contract_")
    agent.close()


def test_graph_cycle_detector_and_budget_lane_routing(tmp_path: Path) -> None:
    # 1-step repeat
    assert _detect_repeating_cycle([("sense", ""), ("sense", ""), ("sense", "")], "sense", "").startswith("anti_loop:")

    # 4-step repeating carousel (3x)
    carousel = [("read_file", "notes.py"), ("rest", ""), ("list_files", ""), ("search_code", "notes")]
    recent = carousel * 2 + carousel[:-1]
    res = _detect_repeating_cycle(recent, "search_code", "notes")
    assert res.startswith("anti_loop_cycle:")

    # Budget lane routing uses fast first on calm ticks, then falls back to slow when fast is exhausted
    agent = ProactiveAgent("budget-test", tmp_path / "cap")
    agent.umwelt.will.volition_gate_open = False
    assert _select_budget_lane(agent) == "fast"
    agent.core.budget.spent_fast_usd = agent.core.budget.fast_cap_usd
    assert _select_budget_lane(agent) == "slow"
    agent.core.budget.spent_slow_usd = agent.core.budget.slow_cap_usd - 0.002
    assert _select_budget_lane(agent) == "slow"  # still >= 0.0005, no premature deadlock at 0.01
    agent.core.budget.spent_slow_usd = agent.core.budget.slow_cap_usd
    assert _select_budget_lane(agent) is None
    agent.close()


@pytest.mark.asyncio
async def test_read_only_exploration_is_not_blocked_by_anti_loop(tmp_path: Path) -> None:
    """Repeated read-only exploration (list_files x3) must not trip the anti-loop guard.

    Regression for benchmark T24: a puppet-synthesis task was blocked by
    "Anti-loop guard: 'list_files()' was called 3+ times consecutively",
    even though listing the workspace is a legitimate zero-cost observation.
    """
    env = DevSandboxEnv(tmp_path / "ws", scenario_id="free_life")
    agent = ProactiveAgent("Sasori-ReadOnly", tmp_path / "capsule")
    # Empty key forces the deterministic fallback planner (no LLM), so the
    # legacy list_files action is what actually runs.
    runner = LangGraphAgentRunner(checkpoint_db=tmp_path / "ckpt.sqlite", openrouter_api_key="")
    try:
        # A fallback planner that insists on listing files every step.
        def _list_planner(_obs: dict[str, object], _agent: ProactiveAgent) -> tuple[str, str, str]:
            return ("Inspect the workspace.", "list_files", "")

        for _ in range(3):
            res = await runner.step(
                agent,
                env,
                thread_id="dev:readonly",
                fallback_planner=_list_planner,
            )
            assert res["blocked_reason"] == "", (
                f"read-only list_files was blocked: {res['blocked_reason']}"
            )
            assert res["action"] == "list_files"
    finally:
        await runner.aclose()
        agent.close()


def test_life_engine_novel_read_flag(tmp_path: Path) -> None:
    eng = LifeEngine("t", tmp_path / "life.json")
    eng.record_tick("read_file", True, is_novel_read=True)
    assert eng.state.files_explored == 1
    assert eng.state.xp == 8
    eng.record_tick("read_file", True, is_novel_read=False)
    assert eng.state.files_explored == 1
    assert eng.state.xp == 8
