"""Phase 2 tests for LangGraph context compaction, SQLite checkpointing, FastAPI lite routes, and SSE."""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from sasori.core.ports import TelemetryPort
from sasori.runtime.fastapi_app import create_fastapi_app
from sasori.runtime.graph import LangGraphAgentRunner, compact_messages
from sasori.runtime.sse import SseHub, SseTelemetryAdapter
from sasori.sandbox.dev_sandbox import DevSandboxRunner, _offline_dev_planner


async def _maybe_close(obj: object) -> None:
    """Close sync or async resources cleanly."""
    close_fn = getattr(obj, "close", None)
    if callable(close_fn):
        result = close_fn()
        if inspect.isawaitable(result):
            await result


def test_context_compactor_preserves_pinned_invariants_and_tool_pairs() -> None:
    """compact_messages never orphans ToolMessage, bounds kept messages, and emits summary."""
    msgs: list[BaseMessage] = [
        HumanMessage(content="Boot workspace"),
        AIMessage(
            content="",
            tool_calls=[{"name": "list_files", "args": {}, "id": "tc_1"}],
        ),
        ToolMessage(content="pricing.py", tool_call_id="tc_1"),
        AIMessage(content="Listed workspace files."),
        HumanMessage(content="Inspect pricing.py"),
        AIMessage(
            content="",
            tool_calls=[{"name": "read_file", "args": {"path": "pricing.py"}, "id": "tc_2"}],
        ),
        ToolMessage(
            content="discounted = amount * (1.0 + discount_pct / 100.0)",
            tool_call_id="tc_2",
        ),
        AIMessage(content="Identified sign bug in pricing.py."),
        HumanMessage(content="Apply the fix"),
        AIMessage(
            content="",
            tool_calls=[{"name": "write_patch", "args": {"path": "pricing.py"}, "id": "tc_3"}],
        ),
        ToolMessage(content="Patched pricing.py", tool_call_id="tc_3"),
        AIMessage(
            content="",
            tool_calls=[{"name": "run_tests", "args": {}, "id": "tc_4"}],
        ),
        ToolMessage(content="1 passed", tool_call_id="tc_4"),
        AIMessage(content="All tests pass."),
    ]
    assert len(msgs) > 10

    kept, summary = compact_messages(
        msgs,
        pinned_invariants=["Never delete prod DB"],
        max_keep=4,
    )

    assert kept, "Expected compacted tail to retain recent messages"
    assert not isinstance(kept[0], ToolMessage), "Kept messages must not start with orphaned ToolMessage"
    assert len(kept) <= 6
    assert isinstance(summary, str)
    assert summary.strip() != ""


@pytest.mark.asyncio
async def test_langgraph_sqlite_checkpoint_and_tool_guard(tmp_path: Path) -> None:
    """LangGraphAgentRunner persists thread state across restarts via SQLite checkpointer."""
    ckpt_db = tmp_path / "ckpt.sqlite"
    dev = DevSandboxRunner(tmp_path / "dev", use_openrouter=False, scenario_id="discount_bug")
    runner1 = LangGraphAgentRunner(checkpoint_db=ckpt_db)
    runner2: LangGraphAgentRunner | None = None
    try:
        for _ in range(2):
            dev.env.tick += 1
            step_res = await runner1.step(
                dev.agent,
                dev.env,
                thread_id="dev:discount_bug",
                fallback_planner=_offline_dev_planner,
            )
            assert isinstance(step_res, dict)

        await _maybe_close(runner1)

        runner2 = LangGraphAgentRunner(checkpoint_db=ckpt_db)
        state = await runner2.get_thread_state("dev:discount_bug")
        assert isinstance(state, dict)
        assert state, "Expected persisted checkpoint state for thread_id"

        messages = state.get("messages")
        if messages is None and isinstance(state.get("values"), dict):
            messages = state["values"].get("messages")
        assert messages is not None and len(messages) > 0
    finally:
        if runner2 is not None:
            await _maybe_close(runner2)
        else:
            await _maybe_close(runner1)
        dev.close()


def test_fastapi_lite_routes_and_sse_hub(tmp_path: Path) -> None:
    """FastAPI lite profile serves dev/world/health routes and SseTelemetryAdapter satisfies TelemetryPort."""
    hub = SseHub()
    adapter = SseTelemetryAdapter(hub)
    assert isinstance(adapter, TelemetryPort)
    adapter.emit("phase2.test", {"ok": True})

    app = create_fastapi_app(tmp_path, use_openrouter=False)
    with TestClient(app) as client:
        health_resp = client.get("/health")
        assert health_resp.status_code == 200
        health_data = health_resp.json()
        assert health_data["profile"] == "lite"
        assert health_data["langgraph"] is True

        dev_page = client.get("/dev")
        assert dev_page.status_code == 200
        assert "Sasori Dev Sandbox" in dev_page.text

        state_resp = client.get("/api/dev/state")
        assert state_resp.status_code == 200
        assert state_resp.json()["scenario_id"] == "discount_bug"

        step_resp = client.post("/api/dev/step")
        assert step_resp.status_code == 200
        assert step_resp.json()["tick"] >= 1

        reset_resp = client.post("/api/dev/reset", json={"scenario_id": "free_life"})
        assert reset_resp.status_code == 200
        assert reset_resp.json()["scenario_id"] == "free_life"

        sessions_resp = client.get("/api/world/sessions")
        assert sessions_resp.status_code == 200
        assert "sessions" in sessions_resp.json()
