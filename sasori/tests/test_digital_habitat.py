"""Tests for Open Digital Habitat (Variant A): challenges, volitional decline, journal, and API."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from sasori.runtime.fastapi_app import create_fastapi_app
from sasori.sandbox.digital_habitat import DigitalHabitatEnv


def test_digital_habitat_full_agency_challenges_decline_and_journal(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    hab_dir = tmp_path / "habitat"
    env = DigitalHabitatEnv(ws, habitat_dir=hab_dir)

    # Full toolset available immediately — no infant/crawler gating
    tool_names = {t.name for t in env.tools("Sasori-Habitat")}
    assert {"inspect_habitat", "write_file", "run_tests", "accept_challenge", "complete_challenge", "decline_challenge", "record_journal"} <= tool_names

    # Accept a challenge, implement solution, and complete it with real pytest verification
    ok_acc, msg_acc = env.execute("Sasori-Habitat", "accept_challenge", "ch_graph_bfs")
    assert ok_acc is True
    assert "ch_graph_bfs" in msg_acc

    bfs_code = (
        "from collections import deque\n\n"
        "def shortest_path(graph: dict[str, list[str]], start: str, goal: str) -> list[str] | None:\n"
        "    if start == goal:\n"
        "        return [start]\n"
        "    q = deque([[start]])\n"
        "    seen = {start}\n"
        "    while q:\n"
        "        path = q.popleft()\n"
        "        for nxt in graph.get(path[-1], []):\n"
        "            if nxt == goal:\n"
        "                return path + [nxt]\n"
        "            if nxt not in seen:\n"
        "                seen.add(nxt)\n"
        "                q.append(path + [nxt])\n"
        "    return None\n"
    )
    ok_w, _ = env.execute("Sasori-Habitat", "write_file", f"graph_paths.py::{bfs_code}")
    assert ok_w is True

    ok_done, msg_done = env.execute("Sasori-Habitat", "complete_challenge", "")
    assert ok_done is True
    assert "completed" in msg_done.lower()
    assert "ch_graph_bfs" in env.completed_challenge_ids

    # Exercise volition: decline another challenge and record a journal entry
    ok_dec, _ = env.execute("Sasori-Habitat", "decline_challenge", "ch_expr_eval::Building my own tool instead")
    assert ok_dec is True
    assert "ch_expr_eval" in env.declined_challenge_ids

    ok_j, _ = env.execute("Sasori-Habitat", "record_journal", "BFS Insight::Deque BFS solved graph paths cleanly.")
    assert ok_j is True
    assert len(env.journal) == 1

    # Persistence across restart
    env2 = DigitalHabitatEnv(ws, habitat_dir=hab_dir, preserve_existing=True)
    assert "ch_graph_bfs" in env2.completed_challenge_ids
    assert "ch_expr_eval" in env2.declined_challenge_ids
    assert len(env2.journal) == 1


def test_brain_api_habitat_mode_reset_and_tick(tmp_path: Path) -> None:
    app = create_fastapi_app(tmp_path, use_openrouter=False)
    with TestClient(app) as client:
        resp = client.post("/api/brain/reset", json={"mode": "habitat"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["mode"] == "habitat"
        assert data["life"] is None
        assert isinstance(data["habitat"], dict)
        assert len(data["habitat"]["open_challenges"]) >= 4
        assert isinstance(data["umwelt"], dict)

        tick_resp = client.post("/api/brain/tick", json={"force": True})
        assert tick_resp.status_code == 200
        tdata = tick_resp.json()
        assert tdata["ok"] is True
        assert tdata["tick"] >= 1
