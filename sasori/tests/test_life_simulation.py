"""Tests for developmental life-stage progression and Brain life_sim API mode."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from sasori.core.life import LifeEngine
from sasori.runtime.fastapi_app import create_fastapi_app


def test_life_engine_progression_from_infant_to_worker(tmp_path: Path) -> None:
    """LifeEngine should progress infant -> crawler -> walker -> worker and consolidate sleep."""
    engine = LifeEngine("test-agent", tmp_path / "life.json")
    assert engine.state.stage == "infant"
    assert engine.unlocked_tool_names() == frozenset({"sense", "rest", "signal"})
    assert engine.is_tool_unlocked("sense")
    assert engine.is_tool_unlocked("rest")
    assert engine.is_tool_unlocked("signal")
    assert not engine.is_tool_unlocked("create_puppet")
    assert not engine.is_tool_unlocked("take_job")

    # Infant -> Crawler: 3 ticks, >= 2 sense, energy >= 35
    assert engine.record_tick("sense", True) is None
    assert engine.record_tick("sense", True) is None
    promo1 = engine.record_tick("signal", True)
    assert promo1 == "promoted:infant->crawler"
    assert engine.state.stage == "crawler"
    assert engine.is_tool_unlocked("read_file")
    assert engine.is_tool_unlocked("remember")
    assert not engine.is_tool_unlocked("create_puppet")

    # Crawler -> Walker: files_explored >= 2, memories_stored >= 1, xp >= 25
    assert engine.record_tick("read_file", True) is None
    assert engine.record_tick("read_file", True) is None
    promo2 = engine.record_tick("remember", True)
    assert promo2 == "promoted:crawler->walker"
    assert engine.state.stage == "walker"
    assert engine.is_tool_unlocked("create_puppet")
    assert not engine.is_tool_unlocked("take_job")

    # Walker -> Worker: (puppets_created >= 1 or xp >= 70) and ticks_alive >= 8
    assert engine.record_tick("create_puppet", True) is None
    promo3 = engine.record_tick("sense", True)
    assert promo3 == "promoted:walker->worker"
    assert engine.state.stage == "worker"
    assert engine.is_tool_unlocked("take_job")
    assert engine.is_tool_unlocked("submit_job")

    # Low energy triggers sleep consolidation
    engine.state.energy = 22.0
    sleep_event = engine.record_tick("sense", True)
    assert sleep_event == "sleep_consolidated"
    assert engine.state.sleep_cycles == 1
    assert engine.state.energy > 20.0


def test_life_world_env_and_brain_api_life_sim_mode(tmp_path: Path) -> None:
    """Brain API should support life_sim mode reset and tick progression."""
    app = create_fastapi_app(tmp_path, use_openrouter=False)
    with TestClient(app) as client:
        resp = client.post("/api/brain/reset", json={"mode": "life_sim"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["mode"] == "life_sim"
        assert isinstance(data["life"], dict)
        assert data["life"]["stage"] == "infant"

        last_data = data
        for _ in range(5):
            tick_resp = client.post("/api/brain/tick", json={"force": True})
            assert tick_resp.status_code == 200
            last_data = tick_resp.json()
            assert last_data["ok"] is True

        life = last_data["life"]
        assert isinstance(life, dict)
        assert last_data["tick"] >= 5
        assert life["ticks_alive"] == 5
        assert "energy" in life
        assert "xp" in life
        assert life["xp"] > 0
        assert isinstance(life["unlocked_tools"], list)
        assert "sense" in life["unlocked_tools"]
