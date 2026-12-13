"""Tests for isolated parallel background loops (`heare.reactive.loops`)."""

from __future__ import annotations

import asyncio

import pytest

from heare.core.state import State
from heare.reactive.agent.graph_state import split_system_context
from heare.reactive.loops import InMemorySessionNotes, LoopRunner, LoopSpec
from heare.reactive.loops.runner import discover_loops


def test_discover_loops_finds_analyst_work_and_factcheck():
    loops = discover_loops()
    assert {"analyst", "work", "factcheck"}.issubset(loops)

    assert loops["analyst"].toolset == "research"

    work = loops["work"]
    assert work.toolset == "work"
    assert work.triggers == frozenset({"heard"})
    assert work.steer_on_heard is True
    assert work.announce is True
    assert work.debounce_s == 0.8
    assert work.cooldown_s == 3.0
    assert work.max_tool_steps == 20
    assert work.history_limit == 12
    assert work.silent_token == "SILENT"

    factcheck = loops["factcheck"]
    assert factcheck.toolset == "research"
    assert factcheck.triggers == frozenset({"said"})
    assert factcheck.announce is True
    assert factcheck.debounce_s == 1.0
    assert factcheck.cooldown_s == 10.0
    assert factcheck.max_tool_steps == 4
    assert factcheck.history_limit == 6
    assert factcheck.silent_token == "SILENT"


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


@pytest.mark.asyncio
async def test_loop_runner_steer_on_heard_queues_messages_without_cancelling():
    state = State()
    started = asyncio.Event()
    proceed = asyncio.Event()
    seen_steers: list[str] = []
    calls = 0

    async def fake_execute(spec: LoopSpec, messages: list[dict], steer=None) -> str:
        nonlocal calls
        calls += 1
        assert steer is not None
        started.set()
        await asyncio.wait_for(proceed.wait(), timeout=2.0)
        steered = await steer()
        if steered:
            seen_steers.append(steered)
        return "Created bar.py with the fix."

    spec = LoopSpec(
        name="work",
        description="test work",
        system_prompt="Work.",
        triggers=frozenset({"heard"}),
        debounce_s=0.0,
        cooldown_s=0.0,
        steer_on_heard=True,
        announce=True,
    )
    announced: list[tuple[str, str]] = []

    async def fake_announce(s: LoopSpec, text: str) -> None:
        announced.append((s.name, text))

    runner = LoopRunner(
        state=state,
        execute=fake_execute,
        history=lambda _n: [{"role": "user", "content": "Create foo.py in src"}],
        loops={"work": spec},
        announce=fake_announce,
    )

    task = asyncio.create_task(runner.run())
    try:
        await asyncio.sleep(0)
        state.emit("heard", text="Create foo.py in src", channel="voice")
        await asyncio.wait_for(started.wait(), timeout=2.0)

        # New heard events while active steer the running loop instead of cancelling it.
        state.emit("heard", text="Actually name it bar.py", channel="voice")
        state.emit("heard", text="And add a docstring", channel="voice")
        await asyncio.sleep(0.02)

        proceed.set()
        await asyncio.sleep(0.03)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert calls == 1
    assert seen_steers == ["Actually name it bar.py\nAnd add a docstring"]
    assert runner.notes.get_all()["work"] == "Created bar.py with the fix."
    assert announced == [("work", "Created bar.py with the fix.")]


@pytest.mark.asyncio
async def test_loop_runner_announce_calls_only_on_non_silent():
    state = State()
    answers = iter(["SILENT", "SILENT because nothing changed", "Port 9790 is correct, not 8080."])
    announced: list[tuple[str, str]] = []
    seen_limits: list[int] = []

    async def fake_execute(spec: LoopSpec, messages: list[dict]) -> str:
        return next(answers)

    async def fake_announce(spec: LoopSpec, text: str) -> None:
        announced.append((spec.name, text))

    def fake_history(limit: int) -> list[dict]:
        seen_limits.append(limit)
        return [{"role": "assistant", "content": "The server runs on port 8080."}]

    spec = LoopSpec(
        name="factcheck",
        description="test factcheck",
        system_prompt="Verify.",
        triggers=frozenset({"said"}),
        history_limit=6,
        announce=True,
    )
    runner = LoopRunner(
        state=state,
        execute=fake_execute,
        history=fake_history,
        loops={"factcheck": spec},
        announce=fake_announce,
    )

    assert await runner.trigger_once(spec) is None
    assert await runner.trigger_once(spec) is None
    assert announced == []

    res = await runner.trigger_once(spec)
    assert res == "Port 9790 is correct, not 8080."
    assert announced == [("factcheck", "Port 9790 is correct, not 8080.")]
    assert runner.notes.get_all()["factcheck"] == "Port 9790 is correct, not 8080."
    assert seen_limits == [6, 6, 6]


@pytest.mark.asyncio
async def test_loop_runner_stop_all_cancels_active_and_pending_loops():
    state = State()
    started = asyncio.Event()
    cancelled_in_exec = asyncio.Event()

    async def blocking_execute(spec: LoopSpec, messages: list[dict], steer=None) -> str:
        started.set()
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            cancelled_in_exec.set()
            raise
        return "done"

    work_spec = LoopSpec(
        name="work",
        description="active",
        system_prompt="Work.",
        triggers=frozenset({"heard"}),
        debounce_s=0.0,
        cooldown_s=0.0,
        steer_on_heard=True,
    )
    pending_spec = LoopSpec(
        name="analyst",
        description="pending",
        system_prompt="Analyze.",
        triggers=frozenset({"heard"}),
        debounce_s=5.0,
        cooldown_s=0.0,
    )
    runner = LoopRunner(
        state=state,
        execute=blocking_execute,
        history=lambda _n: [{"role": "user", "content": "Build the project and run tests"}],
        loops={"work": work_spec, "analyst": pending_spec},
    )

    task = asyncio.create_task(runner.run())
    try:
        await asyncio.sleep(0)
        state.emit("heard", text="Build the project and run tests", channel="voice")
        await asyncio.wait_for(started.wait(), timeout=2.0)

        cancelled = await runner.stop_all()
        assert cancelled == 2
        assert cancelled_in_exec.is_set()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


def test_work_should_run_skips_empty_or_short_greetings():
    work = discover_loops()["work"]
    assert work.should_run is not None

    notes = InMemorySessionNotes()

    class _Ctx:
        session_id = "s1"
        epoch = 1

        def __init__(self, msgs: list[dict]) -> None:
            self.notes = notes
            self._msgs = msgs

        def recent_messages(self, limit: int = 12) -> list[dict]:
            return self._msgs[-limit:]

    assert work.should_run(_Ctx([])) is False
    assert work.should_run(_Ctx([{"role": "user", "content": "hi"}])) is False
    assert work.should_run(_Ctx([{"role": "user", "content": "hey there"}])) is False
    assert work.should_run(_Ctx([{"role": "user", "content": "fix the bug"}])) is True


@pytest.mark.asyncio
async def test_brain_background_loops_wire_role_llm_run_store_announce_and_stop(
    tmp_path, monkeypatch
):
    from heare.brain import Brain
    from heare.config import Settings
    from heare.core import Message

    captured: list[dict] = []

    class _FakeAgentLoop:
        def __init__(self, settings_arg, **kwargs) -> None:
            captured.append({"settings": settings_arg, **kwargs})

        async def run(self, messages, verbs, **kwargs):
            captured[-1]["run_kwargs"] = kwargs
            yield {"type": "delta", "text": "Fixed "}
            yield {"type": "delta", "text": "the bug."}

    monkeypatch.setattr("heare.reactive.agent.loop.AgentLoop", _FakeAgentLoop)

    settings = Settings(
        path=tmp_path / "config.toml",
        identity_file=tmp_path / "settings" / "identity.json",
        db_path=tmp_path / "heare.db",
        memory_dir=tmp_path / "memory",
        events_dir=tmp_path / "events",
        intents_path=tmp_path / "reminders.json",
        parts_dir=tmp_path / "parts",
        work_provider="deepseek",
        work_model="deepseek-v4-pro",
        work_cost_cap=0.75,
        deepseek_api_key="test-key",
    )
    brain = Brain(settings)
    try:
        # First _FakeAgentLoop call was Chat.__init__; drop it before testing loop execution.
        captured.clear()
        heard: list[Message] = []
        monkeypatch.setattr(brain.core, "hear", lambda msg: heard.append(msg))
        brain.core.history.append({"role": "user", "content": "Fix the bug in app"})

        spec = brain.loops.loops["work"]
        out = await brain.loops.trigger_once(spec)
        assert out == "Fixed the bug."
        assert len(captured) == 1
        assert captured[0]["provider"] == "deepseek"
        assert captured[0]["model"] == "deepseek-v4-pro"
        assert captured[0]["max_cost"] == 0.75
        assert captured[0]["max_tool_steps"] == 20
        assert captured[0]["max_work_steps"] == 20
        assert callable(captured[0]["steer"])
        assert captured[0]["approval_gate"] == brain._child_gate
        assert captured[0]["run_kwargs"]["toolset"] == "work"
        assert captured[0]["run_kwargs"]["is_background"] is True

        recent = brain._run_store().recent(limit=5)
        assert len(recent) == 1
        assert recent[0].role == "work"
        assert recent[0].state == "done"
        assert recent[0].workspace == "work"
        assert recent[0].executor == "native"
        assert recent[0].parent_run_id == brain._chat.current_run_id
        assert recent[0].model_identity == {"provider": "deepseek", "model": "deepseek-v4-pro"}
        assert recent[0].result == {"summary": "Fixed the bug."}

        assert len(heard) == 1
        assert heard[0].text == "[work] Fixed the bug."
        assert heard[0].person is False
        assert heard[0].verbatim is False

        async def _fake_stop_all() -> int:
            return 3

        monkeypatch.setattr(brain.loops, "stop_all", _fake_stop_all)
        assert await brain.core.stop_runs() == 3
    finally:
        brain.memory.close()


@pytest.mark.asyncio
async def test_brain_background_loop_records_stopped_and_failed_runs(tmp_path, monkeypatch):
    from heare.brain import Brain
    from heare.config import Settings

    mode = {"kind": "cancel"}

    class _FakeAgentLoop:
        def __init__(self, settings_arg, **kwargs) -> None:
            pass

        async def run(self, messages, verbs, **kwargs):
            yield {"type": "delta", "text": "partial"}
            if mode["kind"] == "cancel":
                raise asyncio.CancelledError()
            raise RuntimeError("boom")

    monkeypatch.setattr("heare.reactive.agent.loop.AgentLoop", _FakeAgentLoop)

    settings = Settings(
        path=tmp_path / "config.toml",
        identity_file=tmp_path / "settings" / "identity.json",
        db_path=tmp_path / "heare.db",
        memory_dir=tmp_path / "memory",
        events_dir=tmp_path / "events",
        intents_path=tmp_path / "reminders.json",
        parts_dir=tmp_path / "parts",
    )
    brain = Brain(settings)
    try:
        brain.core.history.append({"role": "user", "content": "Check why tests fail yesterday"})
        spec = brain.loops.loops["analyst"]
        with pytest.raises(asyncio.CancelledError):
            await brain.loops.trigger_once(spec)

        mode["kind"] = "fail"
        assert await brain.loops.trigger_once(spec) is None

        runs = brain._run_store().recent(limit=5)
        states = [r.state for r in runs]
        assert states == ["failed", "stopped"]
        assert all(r.result == {"summary": "partial"} for r in runs)
    finally:
        brain.memory.close()
