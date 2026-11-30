"""Tests for the deterministic monitor loop (coherence ground truth)."""

from __future__ import annotations

from pathlib import Path

from sasori.core.proactive import ProactiveAgent
from sasori.runtime.monitor import (
    Candidate,
    CriticLoop,
    MonitorLoop,
    _count_invalid_py_files,
    should_commit,
)
from sasori.sandbox.digital_habitat import DigitalHabitatEnv


def test_count_invalid_py_files_detects_broken_code(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "broken.py").write_text("def f(:\n", encoding="utf-8")
    (ws / "ok.py").write_text("def f():\n    return 1\n", encoding="utf-8")

    assert _count_invalid_py_files(ws) == 1


def test_count_invalid_py_files_skips_pycache(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    cache = ws / "__pycache__"
    cache.mkdir(parents=True)
    (cache / "broken.py").write_text("def f(:\n", encoding="utf-8")

    assert _count_invalid_py_files(ws) == 0


def test_monitor_tick_lowers_coherence_on_invalid_files(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    env = DigitalHabitatEnv(ws, habitat_dir=tmp_path / "hab")
    # Place the broken file AFTER env creation: DevSandboxEnv seeds the
    # workspace, which would wipe a pre-existing file.
    (env.workspace_dir / "broken.py").write_text("def f(:\n", encoding="utf-8")
    agent = ProactiveAgent("o1-agent", tmp_path / "cap")

    monitor = MonitorLoop()
    report = monitor.run_tick(
        agent,
        env,
        budget_ratio=1.0,
        tests_healthy=True,
        dirty_files_count=0,
        known_files_count=0,
        total_files_count=1,
    )

    assert report["invalid_files"] == 1
    assert report["coherence"] < 1.0
    assert isinstance(report["volition_gate_open"], bool)
    agent.close()


def test_should_commit_gate_threshold() -> None:
    assert should_commit(Candidate("critic", 0.5, {}), threshold=0.3)
    assert not should_commit(Candidate("critic", 0.2, {}), threshold=0.3)


def test_critic_propose_urgency_from_failures(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    env = DigitalHabitatEnv(ws, habitat_dir=tmp_path / "hab")
    agent = ProactiveAgent("critic-agent", tmp_path / "cap")
    agent.failed_actions = 2
    critic = CriticLoop()
    cand = critic.propose(agent, env)
    assert cand.source == "critic"
    assert cand.urgency >= 0.5
    agent.close()


def test_critic_gated_out_when_calm(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    env = DigitalHabitatEnv(ws, habitat_dir=tmp_path / "hab")
    agent = ProactiveAgent("critic-agent", tmp_path / "cap")
    critic = CriticLoop()
    # No failures, episode not done -> urgency below threshold -> gated out.
    assert critic.run_tick(agent, env) is None
    agent.close()
