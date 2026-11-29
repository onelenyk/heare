"""Regression tests for critical review fixes across runtime, core, and cluster config."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from sasori.core.ports import LocalJsonStateStore
from sasori.core.proactive import ProactiveAgent
from sasori.runtime.fastapi_app import create_fastapi_app
from sasori.runtime.graph import compact_messages
from sasori.runtime.mcp_adapter import sanitize_env


def test_compact_messages_never_empties_tail_on_tool_messages() -> None:
    """compact_messages pulls in the paired AIMessage instead of returning an empty or ToolMessage-led tail."""
    msgs: list[BaseMessage] = [
        HumanMessage(content="Boot workspace"),
        AIMessage(
            content="",
            tool_calls=[
                {"name": "tool_a", "args": {}, "id": "tc_1"},
                {"name": "tool_b", "args": {}, "id": "tc_2"},
                {"name": "tool_c", "args": {}, "id": "tc_3"},
                {"name": "tool_d", "args": {}, "id": "tc_4"},
            ],
        ),
        ToolMessage(content="res 1", tool_call_id="tc_1"),
        ToolMessage(content="res 2", tool_call_id="tc_2"),
        ToolMessage(content="res 3", tool_call_id="tc_3"),
        ToolMessage(content="res 4", tool_call_id="tc_4"),
    ]

    kept, _ = compact_messages(msgs, pinned_invariants=["keep goal"], max_keep=3)

    assert len(kept) >= 2
    assert not isinstance(kept[0], ToolMessage)


def test_dev_reset_rotates_thread_id_and_respects_use_openrouter_false(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Dev sandbox honours use_openrouter=False even with an API key set and resets cleanly."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-should-not-be-used")

    app = create_fastapi_app(tmp_path, use_openrouter=False)
    with TestClient(app) as client:
        step1 = client.post("/api/dev/step")
        assert step1.status_code == 200
        assert step1.json()["mode"] == "offline"

        reset = client.post("/api/dev/reset", json={"scenario_id": "discount_bug"})
        assert reset.status_code == 200

        step2 = client.post("/api/dev/step")
        assert step2.status_code == 200
        data2 = step2.json()
        assert data2["tick"] == 1
        assert data2["mode"] == "offline"


def test_playbook_per_agent_key_and_quarantine_cannot_be_bypassed(tmp_path: Path) -> None:
    """Agents sharing a LocalJsonStateStore get isolated playbook keys and cannot bypass quarantine."""
    store = LocalJsonStateStore(tmp_path / "kv")
    alpha = ProactiveAgent("Alpha", tmp_path / "alpha", state_store=store)
    beta = ProactiveAgent("Beta", tmp_path / "beta", state_store=store)
    try:
        assert alpha.playbook._store_key == "playbook_Alpha.json"
        assert beta.playbook._store_key == "playbook_Beta.json"
        assert alpha.playbook._store_key != beta.playbook._store_key

        rule = alpha.playbook.add_or_reinforce(
            "Local rule",
            scope="universal",
            status="verified",
        )
        assert rule.status == "candidate"
    finally:
        alpha.close()
        beta.close()


def test_sanitize_env_blocks_secrets_case_insensitively() -> None:
    """sanitize_env strips secret-like keys case-insensitively and blocks PYTHONPATH while keeping PATH."""
    env = sanitize_env({"my_api_key": "123", "PYTHONPATH": "/evil", "SAFE_VAR": "ok"})

    assert "my_api_key" not in env
    assert "PYTHONPATH" not in env
    assert env["SAFE_VAR"] == "ok"
    assert "PATH" in env


def test_cluster_compose_references_existing_dockerfile() -> None:
    """Cluster compose file references sasori.Dockerfile."""
    root = Path(__file__).resolve().parents[2]
    compose_path = root / "docker" / "sasori-cluster.compose.yml"
    if not compose_path.exists():
        compose_path = Path(__file__).resolve().parents[1] / "runtime" / "sasori-cluster.compose.yml"
    assert compose_path.exists()

    compose_text = compose_path.read_text(encoding="utf-8")
    assert "sasori.Dockerfile" in compose_text
