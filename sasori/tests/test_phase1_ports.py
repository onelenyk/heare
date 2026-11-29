"""Unit tests for Phase 1 hexagonal ports, Playbook quarantine, and zero-credential puppets."""

from __future__ import annotations

from pathlib import Path

import pytest

from sasori.core.memory import MemoryStore
from sasori.core.ports import (
    LocalJsonStateStore,
    MemoryPort,
    NoOpTelemetry,
    SqliteMemoryAdapter,
    StateStorePort,
    TelemetryPort,
)
from sasori.core.proactive import Playbook, ProactiveAgent


def test_local_adapters_satisfy_core_ports(tmp_path: Path) -> None:
    """Default local adapters conform to StateStorePort, MemoryPort, and TelemetryPort."""
    state_store = LocalJsonStateStore(tmp_path / "state")
    assert isinstance(state_store, StateStorePort)
    state_store.save_json("config", {"theme": "dark"})
    assert state_store.load_json("config", {}) == {"theme": "dark"}

    memory_store = MemoryStore(tmp_path / "memory.sqlite")
    try:
        memory_adapter = SqliteMemoryAdapter(memory_store)
        assert isinstance(memory_adapter, MemoryPort)
        memory_adapter.record_lesson("dev_sandbox", "Always inspect logs first.")
        assert "Always inspect logs first." in memory_adapter.lessons_for("dev_sandbox")
    finally:
        memory_store.close()

    telemetry = NoOpTelemetry()
    assert isinstance(telemetry, TelemetryPort)
    telemetry.emit("phase1.test", {"ok": True})


def test_playbook_quarantine_and_promotion(tmp_path: Path) -> None:
    """Candidate universal rules are quarantined until verified by two wins."""
    playbook = Playbook(tmp_path / "playbook.json")

    universal_rule = playbook.add_or_reinforce(
        "Verify state before mutating external files.",
        scope="universal",
    )
    local_rule = playbook.add_or_reinforce(
        "Read workspace README before running checks.",
        scope="dev_sandbox",
    )

    assert universal_rule.status == "candidate"
    assert local_rule.status == "candidate"

    active_before = playbook.active_rules("dev_sandbox")
    active_ids_before = {rule.id for rule in active_before}
    assert universal_rule.id not in active_ids_before
    assert local_rule.id in active_ids_before

    playbook.record_outcome([universal_rule.id], won=True)
    playbook.record_outcome([universal_rule.id], won=True)

    assert universal_rule.wins >= 2
    assert universal_rule.status == "verified"

    active_after = playbook.active_rules("dev_sandbox")
    assert universal_rule.id in {rule.id for rule in active_after}


def test_zero_credential_puppet_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Puppets execute in a scrubbed environment without parent API credentials."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test-secret-do-not-leak")
    agent = ProactiveAgent("agent-test", tmp_path / "capsule")
    try:
        create_res = agent._run_native_tool(
            "create_puppet",
            "check_env.py::import os; print(os.environ.get('OPENROUTER_API_KEY', 'MISSING'))",
        )
        assert create_res is not None
        created_ok, created_msg = create_res
        assert created_ok, created_msg

        run_res = agent._run_native_tool("puppet:check_env.py", "")
        assert run_res is not None
        run_ok, run_out = run_res
        assert run_ok, run_out
        assert run_out.strip() == "MISSING"
    finally:
        agent.close()
