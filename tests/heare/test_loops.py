"""Tests for isolated parallel background loops (`heare.reactive.loops`)."""

from __future__ import annotations

import asyncio

import pytest

from heare.core.state import State
from heare.reactive.agent.graph_state import split_system_context
from heare.reactive.loops import InMemorySessionNotes, LoopRunner, LoopSpec
from heare.reactive.loops.runner import discover_loops


def test_discover_loops_finds_analyst():
    loops = discover_loops()
    assert "analyst" in loops
    assert loops["analyst"].toolset == "research"


def test_session_notes_reject_stale_epoch_and_render_dynamic_block():
    notes = InMemorySessionNotes()
    epoch1 = notes.bump_epoch()
    assert notes.set_note("analyst", "- Found prior test failure.", epoch=epoch1) is True
    assert "[notes]" in notes.render()

    static, dynamic = split_system_context("You are heare.\n\n" + notes.render())
    assert static == "You are heare."
    assert "- [analyst] - Found prior test failure." in dynamic

    notes.bump_epoch()
    assert notes.set_note("analyst", "- Stale result.", epoch=epoch1) is False
    assert notes.get_all()["analyst"] == "- Found prior test failure."


@pytest.mark.asyncio
async def test_loop_runner_ignores_silent_and_records_findings():
    state = State()
    answers = iter(["SILENT", "- Yesterday test_api failed on timeout."])

    async def fake_execute(spec: LoopSpec, messages: list[dict]) -> str:
        return next(answers)

    spec = LoopSpec(
        name="analyst",
        description="test",
        system_prompt="Analyze.",
        debounce_s=0.0,
        cooldown_s=0.0,
    )
    runner = LoopRunner(
        state=state,
        execute=fake_execute,
        history=lambda _n: [{"role": "user", "content": "Check why the api test failed yesterday"}],
        loops={"analyst": spec},
    )

    assert await runner.trigger_once(spec) is None
    assert runner.notes.get_all() == {}

    res = await runner.trigger_once(spec)
    assert res == "- Yesterday test_api failed on timeout."
    assert runner.notes.get_all()["analyst"] == "- Yesterday test_api failed on timeout."


@pytest.mark.asyncio
async def test_loop_runner_dispatches_on_state_heard_event():
    state = State()
    done = asyncio.Event()

    async def fake_execute(spec: LoopSpec, messages: list[dict]) -> str:
        done.set()
        return "- Note from background loop."

    spec = LoopSpec(
        name="analyst",
        description="test",
        system_prompt="Analyze.",
        debounce_s=0.01,
        cooldown_s=0.0,
    )
    runner = LoopRunner(
        state=state,
        execute=fake_execute,
        history=lambda _n: [{"role": "user", "content": "Please check the logs from yesterday"}],
        loops={"analyst": spec},
    )

    task = asyncio.create_task(runner.run())
    await asyncio.sleep(0)
    state.emit("heard", text="Please check the logs from yesterday", channel="voice")
    await asyncio.wait_for(done.wait(), timeout=2.0)
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert runner.notes.get_all()["analyst"] == "- Note from background loop."
