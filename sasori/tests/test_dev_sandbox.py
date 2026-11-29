"""Tests for DevSandboxEnv, puppet self-synthesis, universal Playbook transfer, and /dev HTTP API."""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest

from sasori.core.proactive import Playbook
from sasori.microscope.server import create_microscope_server
from sasori.sandbox.dev_sandbox import DevSandboxEnv, DevSandboxRunner, _match_patch_snippet


def test_write_patch_tolerates_indentation_drift() -> None:
    """Line-normalized matching finds a multi-line snippet with wrong indentation."""
    content = (
        "def is_expired(created_at, ttl, now):\n"
        "    elapsed = now - created_at\n"
        "    return elapsed < ttl\n"
    )
    # Wrong indentation (8 spaces vs 4) on a multi-line snippet: strip() keeps the
    # interior indent, so branches 1-2 fail and the normalized branch must fire.
    old_part = "        elapsed = now - created_at\n        return elapsed < ttl"
    new_part = "    elapsed = now - created_at\n    return elapsed >= ttl"

    old_clean, new_clean = _match_patch_snippet(content, old_part, new_part)
    assert old_clean == "    elapsed = now - created_at\n    return elapsed < ttl"
    assert new_clean == new_part

    # Exact match still wins over normalized when both present.
    old_clean2, _ = _match_patch_snippet(content, "    elapsed = now - created_at", "X")
    assert old_clean2 == "    elapsed = now - created_at"


def test_write_patch_miss_shows_file_content(tmp_path: Path) -> None:
    """When the snippet is absent, the error carries the real file so the agent can self-correct."""
    env = DevSandboxEnv(tmp_path / "ws", scenario_id="free_life")
    env.workspace_dir.mkdir(parents=True, exist_ok=True)
    (env.workspace_dir / "ttl.py").write_text(
        "def is_expired(created_at: float, ttl: float, now: float) -> bool:\n"
        "    return (now - created_at) < ttl\n",
        encoding="utf-8",
    )

    ok, msg = env.execute(
        "Sasori-T10",
        "write_patch",
        "ttl.py::def is_expired(created_at: int, ttl: int) -> bool:\n"
        "    return time.time() - created_at > ttl\n"
        "=>def is_expired(created_at: float, ttl: float, now: float) -> bool:\n"
        "    return (now - created_at) >= ttl",
    )
    assert ok is False
    assert "is_expired(created_at: float" in msg  # real content shown, not a dead end
    assert "Retry write_patch" in msg


def test_run_tests_targets_specific_file(tmp_path: Path) -> None:
    """run_tests accepts a file target, runs only it, and rejects escapes."""
    env = DevSandboxEnv(tmp_path / "ws", scenario_id="free_life")

    # Add a broken test that would fail the whole suite.
    ok_w, _ = env.execute(
        "Sasori-T10", "write_file", "test_broken.py::def test_boom():\n    assert False\n"
    )
    assert ok_w is True

    # A passing file stays green even though the broken file exists -> only that
    # file was collected.
    ok, _ = env.execute("Sasori-T10", "run_tests", "test_notes.py")
    assert ok is True
    assert env.tests_passed is True

    # The broken file, run in isolation, reports failure.
    ok, out = env.execute("Sasori-T10", "run_tests", "test_broken.py")
    assert ok is False
    assert "test_broken.py" in out

    # A path escaping the workspace is rejected without running pytest.
    ok, out = env.execute("Sasori-T10", "run_tests", "../../outside.py")
    assert ok is False
    assert "Invalid test target" in out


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
