"""Wave 1 production-readiness tests: configs, StateStorePort persistence, auth, and session isolation."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sasori.core.config import SoulConfig
from sasori.core.ports import LocalJsonStateStore
from sasori.core.proactive import ProactiveAgent
from sasori.core.soul import SoulEngine
from sasori.runtime.config import RuntimeConfig
from sasori.runtime.fastapi_app import create_fastapi_app


def test_soul_config_and_core_ports_for_trustbook_self_config(tmp_path: Path) -> None:
    """SoulConfig custom deltas apply to SoulEngine, and TrustBook/SelfConfig persist via StateStorePort."""
    cfg = SoulConfig(
        initial_curiosity=0.50,
        initial_frustration=0.0,
        novel_curiosity_delta=0.25,
        fail_frustration_delta=0.40,
    )
    soul = SoulEngine("Sasori-Cfg", tmp_path / "soul.json", config=cfg)
    assert soul.affect.curiosity == 0.50

    soul.observe_outcome("read_file", "notes.txt", True, "Read notes")
    assert soul.affect.curiosity == 0.75

    soul.observe_outcome("run_cmd", "bad", False, "Command failed")
    assert soul.affect.frustration == 0.40

    kv_dir = tmp_path / "kv"
    store = LocalJsonStateStore(kv_dir)
    agent = ProactiveAgent("Alpha-1", tmp_path / "capsule", state_store=store)

    agent.trustbook.record_positive("Beta-2", "Kept promise")
    agent.self_config.self_improve(
        score=0.85,
        won=True,
        exhausted_count=0,
        failed_actions=0,
        ticks=5,
    )

    assert (kv_dir / "trustbook_Alpha-1.json").is_file()
    assert (kv_dir / "self_config_Alpha-1.json").is_file()

    reloaded = ProactiveAgent("Alpha-1", tmp_path / "capsule_reloaded", state_store=store)
    assert reloaded.trustbook.get("Beta-2").promises_kept == 1
    assert reloaded.self_config.last_score == 0.85


def test_runtime_config_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """RuntimeConfig.from_env() reads OPENROUTER_MODEL, SASORI_API_KEY, and SASORI_LLM_TIMEOUT_S."""
    monkeypatch.setenv("OPENROUTER_MODEL", "anthropic/claude-sonnet-4")
    monkeypatch.setenv("SASORI_API_KEY", "test-key-999")
    monkeypatch.setenv("SASORI_LLM_TIMEOUT_S", "42.5")

    cfg = RuntimeConfig.from_env()
    assert cfg.model == "anthropic/claude-sonnet-4"
    assert cfg.api_key == "test-key-999"
    assert cfg.llm_timeout_s == 42.5


def test_brain_sessions_isolated_from_dev_runner_and_api_key_auth(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """API key protects /api/* except /health, and brain sessions are isolated from dev_runner and each other."""
    monkeypatch.setenv("SASORI_API_KEY", "secret-123")
    headers = {"X-API-Key": "secret-123"}

    app = create_fastapi_app(tmp_path, use_openrouter=False)
    with TestClient(app) as client:
        r_health = client.get("/health")
        assert r_health.status_code == 200

        r_unauth = client.get("/api/brain/state")
        assert r_unauth.status_code == 401

        r_auth = client.get("/api/brain/state", params={"session_id": "default"}, headers=headers)
        assert r_auth.status_code == 200

        r_perceive_def = client.post(
            "/api/brain/perceive",
            json={"session_id": "default", "text": "Stay isolated"},
            headers=headers,
        )
        assert r_perceive_def.status_code == 200
        default_tick_before = r_perceive_def.json()["tick"]
        assert default_tick_before >= 1

        r_dev_reset = client.post(
            "/api/dev/reset",
            json={"scenario_id": "discount_bug"},
            headers=headers,
        )
        assert r_dev_reset.status_code == 200

        r_def_after = client.get(
            "/api/brain/state",
            params={"session_id": "default"},
            headers=headers,
        )
        assert r_def_after.status_code == 200
        assert r_def_after.json()["tick"] == default_tick_before

        r_s1_p = client.post(
            "/api/brain/perceive",
            json={"session_id": "s1", "text": "Message for s1"},
            headers=headers,
        )
        assert r_s1_p.status_code == 200
        r_s1_t = client.post(
            "/api/brain/tick",
            json={"session_id": "s1", "force": True},
            headers=headers,
        )
        assert r_s1_t.status_code == 200

        r_s1_state = client.get("/api/brain/state", params={"session_id": "s1"}, headers=headers)
        r_s2_state = client.get("/api/brain/state", params={"session_id": "s2"}, headers=headers)
        assert r_s1_state.status_code == 200
        assert r_s2_state.status_code == 200
        assert r_s1_state.json()["tick"] >= 2
        assert r_s2_state.json()["tick"] == 0
