"""Tests for Sasori v7 Digital Umwelt, Universal Modes, SkillCompetence, and Volition."""

from __future__ import annotations

from pathlib import Path

from sasori.core.proactive import ProactiveAgent
from sasori.core.umwelt import UNIVERSAL_MODES, SkillCompetence, UmweltEngine
from sasori.runtime.graph import (
    _classify_task_family,
    _select_budget_lane,
)
from sasori.runtime.monitor import _count_invalid_py_files
from sasori.sandbox.life_world import LifeWorldEnv


def test_skill_competence_learning_progress_decays_after_mastery() -> None:
    comp = SkillCompetence(family="simple_contract")
    assert comp.learning_progress >= 0.7
    for _ in range(4):
        comp.record(True)
    # Fully mastered routine yields near-zero learning progress
    assert comp.learning_progress <= 0.1

    hard = SkillCompetence(family="complex_project")
    for outcome in (True, False, True, False):
        hard.record(outcome)
    # Zone of proximal development (50% success) yields high learning progress
    assert hard.learning_progress >= 0.75


def test_umwelt_interoception_volition_gate_and_commit_will(tmp_path: Path) -> None:
    umw = UmweltEngine("agent-v7", tmp_path / "umwelt.json")
    assert umw.will.mode in UNIVERSAL_MODES

    # Agent exercises own Will: commit to BUILD with high resolve
    will = umw.commit_will(
        "BUILD",
        "Build a reusable toolkit unifying my modules",
        rationale="Simple contracts no longer give learning progress",
        resolve=0.80,
    )
    assert will.mode == "BUILD"
    assert will.volition_gate_open is False
    assert will.resolve == 0.80

    # Mild pressure does NOT override high resolve
    umw.update_interoception(
        budget_ratio=0.8,
        channel_ok=True,
        tests_healthy=True,
        dirty_files_count=0,
        known_files_count=5,
        total_files_count=6,
        active_family="self_build",
        has_user_msg=False,
    )
    assert umw.will.mode == "BUILD"
    assert umw.will.volition_gate_open is False

    # High surprise (unexpected failures) opens Volition Gate and routes to slow lane
    umw.record_outcome(action="run_tests", ok=False, novelty=True, task_family="")
    umw.record_outcome(action="run_tests", ok=False, novelty=True, task_family="")
    umw.evaluate_volition_gate()
    assert umw.interoception.surprise >= 0.5
    assert umw.will.volition_gate_open is True
    assert umw.should_use_slow_lane() is True

    # Physical vitality depletion triggers honest STILLNESS hibernation
    umw.update_interoception(
        budget_ratio=0.01,
        channel_ok=True,
        tests_healthy=True,
        dirty_files_count=0,
        known_files_count=5,
        total_files_count=5,
    )
    assert umw.will.mode == "STILLNESS"
    assert umw.will.hibernation_requested is True


def test_broken_tests_raise_stabilize_pressure_and_open_choice(tmp_path: Path) -> None:
    """A self-inflicted break (failing tests) must feel like pressure, not a command.

    Chain: tests unhealthy -> coherence falls -> STABILIZE pressure rises above
    resolve -> Volition Gate opens, handing the agent a conscious choice rather
    than a forced mode. This is the "pain as an impulse, not an order" contract.
    """
    umw = UmweltEngine("agent-self", tmp_path / "umwelt.json")
    umw.commit_will("BUILD", "Ship a feature", rationale="test", resolve=0.55)

    # The agent broke something: tests now failing.
    umw.update_interoception(
        budget_ratio=1.0,
        channel_ok=True,
        tests_healthy=False,
        dirty_files_count=1,
        known_files_count=10,
        total_files_count=10,
    )
    # Coherence reflects the break.
    assert umw.interoception.coherence < 1.0

    pressures = umw.mode_pressures()
    assert pressures["STABILIZE"] > 0.0

    # The break raises pressure past resolve only after the agent has held its
    # current course for a few outcomes (each real step records an outcome and
    # advances ticks_held). Then — and only then — the choice opens.
    for _ in range(3):
        umw.record_outcome(action="run_tests", ok=False, novelty=False, task_family="")
        umw.evaluate_volition_gate()
    assert umw.will.volition_gate_open is True
    # The choice opens; the mode is NOT forced — the agent still decides.
    assert umw.will.mode == "BUILD"

    # The agent may consciously choose to stabilize.
    umw.commit_will("STABILIZE", "Repair my break", rationale="felt the drop", resolve=0.6)
    assert umw.will.mode == "STABILIZE"


def test_investigation_streak_lowers_coherence_and_opens_gate(tmp_path: Path) -> None:
    """A stuck read-only streak must feel like pressure, not a command.

    Chain: 4+ consecutive read-only steps -> coherence falls below its clean
    value -> STABILIZE pressure rises past resolve -> the Volition Gate opens
    for a conscious choice, while the mode is never forced.
    """
    umw = UmweltEngine("agent-investigate", tmp_path / "umwelt.json")
    umw.commit_will("EXPLORE", "Map the workspace", rationale="r", resolve=0.55)
    clean = umw.interoception.coherence
    assert clean == 1.0

    # A mutating action resets the streak.
    umw.record_investigation_step("write_file")
    assert umw._investigation_streak == 0

    # Four read-only steps accumulate the streak and lower coherence (felt).
    for _ in range(4):
        umw.record_investigation_step("read_file")
    assert umw._investigation_streak == 4
    assert umw.interoception.coherence < clean
    assert umw.mode_pressures()["STABILIZE"] > 0.0

    # An expressed conclusion (say) clears the streak.
    umw.clear_investigation_streak()
    assert umw._investigation_streak == 0

    # Hold the course for a few outcomes, then the felt pressure opens the gate
    # via evaluate_volition_gate — never by forcing the mode.
    umw.will.resolve = 0.05
    for _ in range(3):
        umw.record_outcome(action="run_tests", ok=True, novelty=False, task_family="")
        umw.evaluate_volition_gate()

    assert umw.will.volition_gate_open is True
    assert umw.will.mode == "EXPLORE"


def test_count_invalid_py_files_detects_broken_helper(tmp_path: Path) -> None:
    """The counter finds a non-test .py that no longer compiles — the broken.py case."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "notes.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (ws / "broken.py").write_text("def invalid_syntax(:\n    pass\n", encoding="utf-8")
    (ws / "test_notes.py").write_text("from notes import f\n\ndef test_f():\n    assert f() == 1\n", encoding="utf-8")

    assert _count_invalid_py_files(ws) == 1  # only broken.py

    # Fix it → zero invalid.
    (ws / "broken.py").write_text("def ok():\n    return 2\n", encoding="utf-8")
    assert _count_invalid_py_files(ws) == 0


def test_invalid_py_files_lower_coherence_even_when_tests_green(tmp_path: Path) -> None:
    """Ground truth: a non-test .py that no longer compiles hurts coherence.

    tests_healthy can stay True (pytest only collects test_*.py), so the old
    signal missed a broken helper file. invalid_files_count is the world-check
    that keeps coherence honest — the agent feels the break it caused.
    """
    umw = UmweltEngine("agent-honest", tmp_path / "umwelt.json")
    umw.update_interoception(
        budget_ratio=1.0,
        channel_ok=True,
        tests_healthy=True,  # pytest green — but the world is not
        dirty_files_count=0,
        known_files_count=10,
        total_files_count=10,
        invalid_files_count=1,  # broken.py exists and no longer compiles
    )
    assert umw.interoception.coherence < 1.0

    # With a clean world, coherence stays full even with other noise at zero.
    umw2 = UmweltEngine("agent-clean", tmp_path / "umwelt2.json")
    umw2.update_interoception(
        budget_ratio=1.0,
        channel_ok=True,
        tests_healthy=True,
        dirty_files_count=0,
        known_files_count=10,
        total_files_count=10,
        invalid_files_count=0,
    )
    assert umw2.interoception.coherence == 1.0


def test_proactive_agent_set_will_native_tool_and_routing(tmp_path: Path) -> None:
    agent = ProactiveAgent("volition-agent", tmp_path / "cap")
    tool_names = {t.name for t in agent.native_tools()}
    assert "set_will" in tool_names

    res = agent._run_native_tool(
        "set_will",
        "EXPLORE::Map unknown workspace structure::High uncertainty::0.72",
    )
    assert res is not None
    ok, msg = res
    assert ok is True
    assert "EXPLORE" in msg
    assert agent.umwelt.will.mode == "EXPLORE"
    assert agent.umwelt.will.resolve == 0.72

    # Calm state with closed Volition Gate routes to fast lane
    agent.umwelt.interoception.surprise = 0.0
    agent.umwelt.will.volition_gate_open = False
    assert _select_budget_lane(agent) == "fast"

    # High surprise routes to slow lane (Active Inference)
    agent.umwelt.interoception.surprise = 0.65
    assert _select_budget_lane(agent) == "slow"

    # Conscious STILLNESS pause sets hibernation_requested
    res_pause = agent._run_native_tool(
        "set_will",
        "STILLNESS::Pause and consolidate after finishing my project::No open pressure::0.9",
    )
    assert res_pause is not None and res_pause[0] is True
    assert agent.umwelt.will.hibernation_requested is True
    agent.close()


def test_life_world_sanitizes_quoted_filenames(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    env = LifeWorldEnv(ws, life_dir=tmp_path / "life")
    env.life.state.stage = "worker"
    env.life.save()

    ok, _ = env.execute("Sasori-Life", "write_file", '"slugify_v8.py::x = 1\n')
    assert ok is True
    assert (ws / "slugify_v8.py").is_file()
    assert not (ws / '"slugify_v8.py').exists()


def test_task_family_classification_is_goal_level() -> None:
    # Intermediate write_file / run_tests inside a contract do NOT pollute SkillCompetence
    assert _classify_task_family("write_file", {"id": "job_calc"}) == ""
    assert _classify_task_family("run_tests", {"id": "job_calc"}) == ""
    assert _classify_task_family("submit_job", {"id": "job_calc"}) == "simple_contract"
    # Standalone self-directed build outside contracts counts as self_build
    assert _classify_task_family("write_file", None) == "self_build"
    assert _classify_task_family("create_puppet", None) == "puppet_tooling"
