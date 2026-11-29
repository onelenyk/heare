"""Tests for DevSandboxEnv, puppet self-synthesis, universal Playbook transfer, and /dev HTTP API."""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest

from sasori.core.proactive import Playbook
from sasori.microscope.server import create_microscope_server
from sasori.sandbox.dev_sandbox import DevSandboxRunner


@pytest.mark.asyncio
async def test_dev_sandbox_fixes_bug_and_synthesizes_puppet(tmp_path: Path) -> None:
    runner = DevSandboxRunner(tmp_path / "dev", use_openrouter=False, scenario_id="discount_bug")
    try:
        # Initially tests fail
        ok_init, _ = runner.env.execute("Sasori-Dev", "run_tests", "")
        assert ok_init is False
        assert runner.env.tests_stale is False

        # Agent autonomously runs tests -> reads files -> creates puppet -> patches -> verifies pytest passes
        for _ in range(15):
            res = await runner.step()
            if res["done"]:
                break

        assert runner.env.tests_passed is True, (runner.history, runner.env.last_test_output)
        assert runner.env.tests_stale is False
        assert "puppet:py_stats.py" in {t.name for t in runner.agent.native_tools()}

        # Verify synthesized puppet actually executes
        ok_pup, out_pup = runner.agent._run_native_tool("puppet:py_stats.py", "") or (False, "")
        assert ok_pup is True
        assert "py_files:" in out_pup

        # Test universal Playbook transfer from Mini-World sessions
        world_pb_path = tmp_path / "world" / "sessions" / "s-1" / "agents" / "alpha" / "playbook.json"
        pb = Playbook(world_pb_path)
        pb.add_or_reinforce("Always inspect local state before patching.", scope="universal", confidence=0.8)
        imported = runner.import_universal_playbook(tmp_path / "world")
        assert imported >= 1
    finally:
        runner.close()


def test_dev_sandbox_http_routes(tmp_path: Path) -> None:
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
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/dev", timeout=3) as resp:
            assert resp.status == 200
            assert "Sasori Dev Sandbox" in resp.read().decode("utf-8")

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/dev/state", timeout=3) as resp:
            st = json.loads(resp.read().decode("utf-8"))
            assert st["scenario_id"] == "discount_bug"
            assert "pricing.py" in st["files"]

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/dev/reset",
            data=json.dumps({"scenario_id": "rate_limiter"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            st2 = json.loads(resp.read().decode("utf-8"))
            assert st2["scenario_id"] == "rate_limiter"
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=2)


def test_dev_sandbox_free_life_has_no_goal_and_lives_past_passing_tests(tmp_path: Path) -> None:
    runner = DevSandboxRunner(tmp_path, use_openrouter=False, scenario_id="free_life")
    try:
        assert runner.env.main_goal == ""
        assert runner.agent.personal_goal == ""
        ok, _ = runner.env.execute("Sasori-Dev", "run_tests", "")
        assert ok is True
        assert runner.env.is_done() is False
    finally:
        runner.close()


def test_proactive_agent_preserves_full_last_tool_result(tmp_path: Path) -> None:
    import asyncio

    runner = DevSandboxRunner(tmp_path, use_openrouter=False, scenario_id="discount_bug")
    try:
        asyncio.run(runner.step())  # run_tests
        asyncio.run(runner.step())  # read_file(pricing.py)
        assert "def final_price" in runner.agent.last_tool_result
        assert "round(discounted * (1.0 + tax_pct / 100.0), 2)" in runner.agent.last_tool_result
    finally:
        runner.close()
