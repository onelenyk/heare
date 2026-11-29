"""Tests for native ProactiveAgent, Playbook/SelfConfig self-improvement, and multiplayer MiniWorld."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from sasori.core.proactive import Playbook, SelfConfig, TrustBook
from sasori.microscope.server import create_microscope_server
from sasori.sandbox.mini_world import AutonomousWorldRunner


def test_playbook_trustbook_and_self_config_rollback(tmp_path: Path) -> None:
    pb = Playbook(tmp_path / "playbook.json")
    r1 = pb.add_or_reinforce("Keep energy reserve >= 20 before long trips.", scope="universal")
    pb.add_or_reinforce("Coordinate wood/stone split in coop.", scope="mini_world")
    assert len(pb.active_rules("mini_world")) == 1  # r1 is quarantined as candidate
    pb.record_outcome([r1.id], won=True)
    pb.record_outcome([r1.id], won=True)
    assert len(pb.active_rules("mini_world")) == 2
    assert pb.active_rules("other_domain")[0].id == r1.id  # verified universal transfers across domains!
    assert len(pb.active_rules("other_domain")) == 1

    # Self-tuning + automatic rollback when score drops sharply
    sc = SelfConfig(tmp_path / "self_config.json")
    sc.self_improve(score=80.0, won=True, exhausted_count=1, failed_actions=0, ticks=30)
    assert sc.energy_reserve == 25
    sc.self_improve(score=40.0, won=False, exhausted_count=0, failed_actions=2, ticks=60)
    assert sc.energy_reserve == 20  # rolled back!
    assert any("Rolled back" in line for line in sc.tuning_log)

    tb = TrustBook(tmp_path / "trustbook.json")
    tb.record_positive("Beta", "Shared wood")
    assert tb.get("Beta").trust > 0.5
    tb.record_negative("Gamma", "Hoarded iron")
    assert tb.get("Gamma").trust < 0.5


@pytest.mark.asyncio
async def test_multiplayer_coop_and_rivals_with_fog_of_war(tmp_path: Path) -> None:
    # 1. Co-op team builds shared house in Fog of War + auto_train leaves artifacts
    # A fixed seed makes the world deterministic, so the 95-step budget is stable.
    runner = AutonomousWorldRunner(
        tmp_path / "coop",
        use_openrouter=False,
        mode="coop",
        num_agents=2,
        fog_of_war=True,
        seed=20241129,
    )
    try:
        # Native tools + puppets are preserved alongside environment tools
        puppet_path = runner.agents[0].capsule.puppets_dir / "helper.py"
        puppet_path.parent.mkdir(parents=True, exist_ok=True)
        puppet_path.write_text("print('ok')\n", encoding="utf-8")
        tool_names = {t.name for t in runner.agents[0].all_tools(runner.world)}
        assert {"recall", "remember", "puppet:helper.py", "explore", "say", "give"}.issubset(tool_names)

        runner.world.inject_event("storm")
        for _ in range(95):
            res = await runner.step()
            if res["done"]:
                break
        assert runner.world.goal_done is True
        assert runner.world.house_stage_idx == 4
        assert len(runner.episodes_history) == 1
        assert len(runner.agents[0].playbook.rules) >= 1

        # 2. Rivals competitive mode: one agent wins first
        runner.reset(mode="rivals", num_agents=2, fog_of_war=True, seed=20241129)
        for _ in range(110):
            res = await runner.step()
            if res["done"]:
                break
        assert runner.world.goal_done is True
        assert runner.world.winner in ("Alpha", "Beta")

        # 3. Free Life mode: no external goal, agents generate self_goal from IntrinsicDrives
        runner.reset(mode="free_life", num_agents=2, fog_of_war=True, seed=20241129)
        for _ in range(15):
            await runner.step()
        snap = runner.snapshot()
        assert snap["mode"] == "free_life"
        assert snap["agents_brain"][0]["self_goal"] != ""
        assert snap["agents_brain"][0]["drives"]["dominant"] in {
            "survival",
            "curiosity",
            "safety",
            "social",
            "mastery",
        }

        # 4. Anti-loop: move_to current tile is rejected cleanly
        runner.reset(mode="free_life", num_agents=2, fog_of_war=True, seed=20241129)
        ok_same, msg_same = runner.world.execute("Alpha", "move_to", "camp")
        assert ok_same is False
        assert "Already at camp" in msg_same

        # 5. Free Life never stops on goal_done even if build is called after 4/4
        runner.world.shared_stage_idx = 4
        runner.world.agents["Alpha"].x = runner.world.nodes["site"].x
        runner.world.agents["Alpha"].y = runner.world.nodes["site"].y
        ok_b, _ = runner.world.execute("Alpha", "build", "")
        assert ok_b is False
        assert runner.world.goal_done is False

        # 6. Expanded world (14x10, water/ruins/tower, heal/take, custom agent_configs)
        runner.reset(
            mode="mixed",
            num_agents=2,
            agent_configs=[
                {"persona": "guardian", "personal_goal": "Protect Alpha camp"},
                {"persona": "explorer", "personal_goal": "Map ruins and tower"},
            ],
        )
        assert runner.world.width == 14
        assert {"spring_lake", "ancient_ruins", "watchtower"}.issubset(set(runner.world.nodes.keys()))
        assert runner.agents[0].persona == "guardian"
        assert runner.agents[1].personal_goal == "Map ruins and tower"
        runner.world.agents["Beta"].hp = 60
        ok_heal, _ = runner.world.execute("Alpha", "heal", "Beta")
        assert ok_heal is True
        assert runner.world.agents["Beta"].hp == 75
        snap_exp = runner.snapshot()
        assert "Alpha" in snap_exp["explored_by_agent"]
        assert snap_exp["agents"][0]["stats"]["helped"] == 1
    finally:
        runner.close()


def test_world_http_routes_and_auto_train(tmp_path: Path) -> None:
    srv = create_microscope_server(
        tmp_path / "target",
        host="127.0.0.1",
        port=0,
        interactive=True,
        use_openrouter=False,
    )
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/world", timeout=3) as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert "Sasori Mini-World" in html

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/world/state?view_as=Alpha", timeout=3) as resp:
            st = json.loads(resp.read().decode("utf-8"))
            assert st["num_agents"] == 2
            assert st["fog_of_war"] is True
            assert st["explored_cells"] is not None

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/world/train",
            data=json.dumps({"episodes": 2, "view_as": "all"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            trained = json.loads(resp.read().decode("utf-8"))
            assert trained["ok"] is True
            assert len(trained["episodes_history"]) == 2

        # Background session runs on server without browser polling
        req_sess = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/world/sessions",
            data=json.dumps({"name": "BgTest", "mode": "free_life", "auto_start": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_sess, timeout=5) as resp:
            created = json.loads(resp.read().decode("utf-8"))
            sid = created["session_id"]
            assert created["session_status"] == "running"

        time.sleep(0.5)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/world/sessions", timeout=3) as resp:
            listing = json.loads(resp.read().decode("utf-8"))
            assert len(listing["sessions"]) == 2

        req_pause = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/world/sessions/pause",
            data=json.dumps({"session_id": sid}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_pause, timeout=5) as resp:
            paused = json.loads(resp.read().decode("utf-8"))
            assert paused["session_status"] in ("paused", "done")
            assert paused["tick"] >= 1
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=2)
