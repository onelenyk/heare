"""Delegation: an orchestrator farms subtasks to isolated sub-agents that share nothing mutable."""

from __future__ import annotations

from pathlib import Path

import pytest

from sasori.core.proactive import ProactiveAgent
from sasori.runtime.delegation import (
    SubagentResult,
    _copy_workspace,
    _snapshot,
    format_subagent_result,
    run_subagent,
)
from sasori.runtime.graph import LangGraphAgentRunner
from sasori.sandbox.dev_sandbox import DevSandboxEnv


def test_workspace_copy_is_isolated(tmp_path: Path) -> None:
    """A sub-agent edits a copy; the parent workspace is untouched."""
    parent_ws = tmp_path / "parent"
    parent_ws.mkdir()
    (parent_ws / "notes.py").write_text("x = 1\n", encoding="utf-8")

    scratch = tmp_path / "scratch"
    iso = scratch / "sub" / "workspace"
    _copy_workspace(parent_ws, iso)

    # Sub-agent changes the copy.
    (iso / "notes.py").write_text("x = 2\n", encoding="utf-8")
    (iso / "new_file.py").write_text("print('new')\n", encoding="utf-8")

    # Parent unchanged.
    assert (parent_ws / "notes.py").read_text(encoding="utf-8") == "x = 1\n"
    assert not (parent_ws / "new_file.py").exists()

    before = _snapshot(parent_ws)
    after = _snapshot(iso)
    diff = {k: v for k, v in after.items() if before.get(k) != v}
    for k in after.keys() - before.keys():
        diff[k] = after[k]
    assert diff["notes.py"] == "x = 2\n"
    assert diff["new_file.py"] == "print('new')\n"


@pytest.mark.asyncio
async def test_run_subagent_delegates_and_reports_changes(tmp_path: Path) -> None:
    """run_subagent runs an isolated sub-agent and reports what it changed."""
    parent_ws = tmp_path / "ws"
    parent_ws.mkdir()
    (parent_ws / "notes.py").write_text("old\n", encoding="utf-8")

    parent = ProactiveAgent("Sasori-Orchestrator", tmp_path / "parent-capsule")
    # Empty key forces the deterministic fallback planner (no LLM), so the
    # sub-agent follows the given read/rewrite/verify script exactly.
    runner = LangGraphAgentRunner(checkpoint_db=tmp_path / "cp.sqlite", openrouter_api_key="")

    # A deterministic sub-agent: read once, then rewrite the file, then done.
    seen = {"steps": 0}

    def _planner(_obs: dict[str, object], _agent: ProactiveAgent) -> tuple[str, str, str]:
        seen["steps"] += 1
        if seen["steps"] == 1:
            return ("Inspect the file.", "read_file", "notes.py")
        if seen["steps"] == 2:
            return ("Rewrite the file.", "write_file", "notes.py::new\n")
        return ("Verify the result.", "read_file", "notes.py")

    try:
        result = await run_subagent(
            parent=parent,
            graph_runner=runner,
            subtask="Rewrite notes.py to say 'new'",
            workspace_dir=parent_ws,
            scratch_root=tmp_path / "scratch",
            max_steps=4,
            fallback_planner=_planner,
        )
        assert isinstance(result, SubagentResult)
        assert result.subagent_id.startswith("sub-")
        assert result.steps >= 1
        assert result.changed_files
        assert result.changed_files.get("notes.py") == "new\n"

        # Parent workspace untouched by the sub-agent's edit.
        assert (parent_ws / "notes.py").read_text(encoding="utf-8") == "old\n"

        summary = format_subagent_result(result)
        assert result.subagent_id in summary
        assert "subtask" in summary
    finally:
        await runner.aclose()
        parent.close()


def test_delegate_requires_subtask_description() -> None:
    """Empty delegate arg is rejected before any sub-agent spawns."""
    env = DevSandboxEnv(Path("/tmp/never-created"), scenario_id="free_life")
    agent = ProactiveAgent("Sasori-X", Path("/tmp/never-created-capsule"))
    runner = LangGraphAgentRunner(checkpoint_db=None)
    # We assert only the guard contract via the arg-emptiness branch indirectly:
    # the runner method is async; check it via asyncio.
    import asyncio

    async def _go() -> None:
        # Build a minimal _StepContext manually to call _execute_delegate.
        from sasori.runtime.graph import _StepContext

        ctx_ = _StepContext(
            agent=agent,
            env=env,
            fallback_planner=lambda o, a: ("", "look", ""),
            trace_id="t",
        )
        ok, msg = await runner._execute_delegate(ctx_, "   ")
        assert ok is False
        assert "requires a subtask" in msg

    asyncio.run(_go())
    agent.close()


def test_shared_state_sync_between_two_agents(tmp_path: Path) -> None:
    """Agents sharing one StateStorePort see each other's shared_write via shared_read."""
    from sasori.core.ports import LocalJsonStateStore

    store = LocalJsonStateStore(tmp_path / "team-state")
    a = ProactiveAgent("Sasori-A", tmp_path / "a", state_store=store)
    b = ProactiveAgent("Sasori-B", tmp_path / "b", state_store=store)
    try:
        ok, msg = a._run_native_tool("shared_write", "goal::ship it")
        assert ok is True
        assert "goal" in msg

        ok2, msg2 = b._run_native_tool("shared_read", "goal")
        assert ok2 is True
        assert "ship it" in msg2

        # Sanitization: unsafe keys are normalized, not rejected.
        ok3, msg3 = a._run_native_tool("shared_write", "evil/../key::v")
        assert ok3 is True
        ok4, msg4 = b._run_native_tool("shared_read", "")
        assert ok4 is True
    finally:
        a.close()
        b.close()
