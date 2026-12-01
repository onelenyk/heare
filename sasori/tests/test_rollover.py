"""Tests for append-only Master Rollover, [handoff], and direct volition routing."""

from __future__ import annotations

import asyncio
from pathlib import Path

from langchain_core.messages import AIMessage

from sasori.core.proactive import ProactiveAgent
from sasori.runtime.brain_sessions import BrainSession
from sasori.runtime.graph import LangGraphAgentRunner
from sasori.runtime.monitor import MergeGate
from sasori.sandbox.dev_sandbox import DevSandboxEnv


def test_brain_session_rollover_advances_thread_epoch_and_builds_handoff(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cap = tmp_path / "cap"
    agent = ProactiveAgent("rollover-agent", cap)
    agent.umwelt.commit_will(
        mode="BUILD",
        commitment="ship cognitive sessions",
        rationale="clean architecture",
        resolve=0.8,
    )
    agent.recent_says.append("Тримаю фокус на чистій архітектурі.")
    env = DevSandboxEnv(ws, scenario_id="free_life")
    session = BrainSession(
        session_id="s1",
        tenant_id="t1",
        session_dir=tmp_path / "sess",
        agent=agent,
        env=env,
    )

    gate = MergeGate(epoch=1)
    old_thread = session.thread_id()

    async def _noop_worker() -> tuple[bool, str]:
        await asyncio.sleep(0.1)
        return True, "ok"

    async def _run() -> str:
        job = session.workers.spawn("run tests", _noop_worker)
        handoff = session.rollover(
            gate=gate,
            tail_messages=[{"role": "user", "content": "як там тести?"}],
            handoff_thought="Потрібно дочекатись результату тестів.",
        )
        assert job.job_id in handoff
        await session.stop_workers()
        return handoff

    handoff = asyncio.run(_run())
    new_thread = session.thread_id()

    assert old_thread != new_thread
    assert session.seq == 1
    assert gate.epoch == 2
    assert f"[handoff from={old_thread} to={new_thread}]" in handoff
    assert "mode=BUILD; commitment=ship cognitive sessions" in handoff
    assert "«Тримаю фокус на чистій архітектурі.»" in handoff
    assert "як там тести?" in handoff
    assert "handoff_thought: Потрібно дочекатись результату тестів." in handoff
    agent.close()


def test_route_after_plan_routes_direct_volition_without_tool_call() -> None:
    runner = LangGraphAgentRunner()
    ai_vol = AIMessage(content="Починаю будувати.", additional_kwargs={"volition_committed": True})
    assert runner._route_after_plan({"messages": [ai_vol]}) == "volition"

    ai_act = AIMessage(
        content="",
        tool_calls=[{"name": "shell", "args": {"command": "ls"}, "id": "c1", "type": "tool_call"}],
    )
    assert runner._route_after_plan({"messages": [ai_act]}) == "act"
