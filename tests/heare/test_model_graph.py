"""Unit tests for Stage 1: 4-node LangGraph engine in ``heare.model``."""

from __future__ import annotations

import asyncio
import inspect
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from heare.reactive.agent.chat import Chat
from heare.reactive.agent.graph_nodes import GraphRuntime
from heare.reactive.agent.graph_state import (
    _detect_repeating_cycle,
    compact_messages,
    split_system_context,
)


class _FakeSettings:
    llm_provider = "deepseek"
    deepseek_api_key = "test-key"
    deepseek_model = "deepseek-v4-flash"
    deepseek_base_url = "https://api.deepseek.com/v1"


class _FakeTools:
    def __init__(self, lookup_names: set[str] | None = None) -> None:
        self._lookup = lookup_names or {"recall"}
        self.calls: list[tuple[str, dict]] = []

    def verbs(self):
        async def _run_recall(args: dict) -> str:
            self.calls.append(("recall", args))
            return f"recalled:{args.get('query', '')}"

        async def _run_delegate(args: dict) -> str:
            self.calls.append(("delegate", args))
            return "delegated"

        return {
            "recall": ({"type": "function", "function": {"name": "recall"}}, _run_recall),
            "delegate": ({"type": "function", "function": {"name": "delegate"}}, _run_delegate),
        }

    def acknowledging(self) -> set[str]:
        return {"delegate"}

    def read_only(self, name: str) -> bool:
        return name in self._lookup

    def lookup(self, name: str) -> bool:
        return name in self._lookup


def test_lazy_imports_do_not_load_langgraph_on_module_import():
    code = (
        "import sys; "
        "import heare.reactive.agent.chat, heare.reactive.agent.graph_nodes, heare.reactive.agent.graph_state; "
        "assert 'langgraph' not in sys.modules, 'langgraph imported eagerly'; "
        "assert 'langchain_core' not in sys.modules, 'langchain_core imported eagerly'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_split_system_context_separates_static_and_dynamic():
    static = "You are a helpful assistant."
    dynamic = "\n\nThe system's record of work (not your words). Running now: 1."
    s_part, d_part = split_system_context(static + dynamic)
    assert s_part == static
    assert d_part.startswith("[state]\n")
    assert d_part.endswith("\n[/state]")
    assert "Running now: 1." in d_part


def test_compact_messages_never_splits_tool_call_pair():
    msgs = [
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "q2"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "name": "recall", "content": "r1"},
        {"role": "assistant", "content": "a2"},
        {"role": "user", "content": "q3"},
    ]
    # max_keep=3 would cut at index 4 (the ToolMessage); must back up to index 3.
    kept, summary = compact_messages(msgs, pinned_invariants=["stay honest"], max_keep=3)
    assert kept[0]["role"] == "assistant"
    assert kept[0].get("tool_calls")
    assert kept[1]["role"] == "tool"
    assert "[user] q1" in summary


def test_detect_repeating_cycle_canonicalizes_args_and_detects_periods():
    recent = [
        ("recall", '{"a": 1, "b": 2}'),
        ("recall", '{"b": 2, "a": 1}'),
        ("recall", '{"a": 1, "b": 2}'),
    ]
    assert _detect_repeating_cycle(recent, "recall", {"b": 2, "a": 1}).startswith("anti_loop:")

    cycle_2 = [("a", "{}"), ("b", "{}")] * 2 + [("a", "{}")]
    assert _detect_repeating_cycle(cycle_2, "b", {}) == "anti_loop_cycle:a->b"


@pytest.mark.asyncio
async def test_chat_streams_deltas_and_satisfies_model_protocol(monkeypatch):
    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        yield {"type": "delta", "text": "Hello "}
        yield {"type": "delta", "text": "world!"}
        yield {"type": "usage", "provider": "deepseek", "model": cfg.model, "input_tokens": 5, "output_tokens": 2}

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    chat = Chat(_FakeSettings())
    assert inspect.isasyncgenfunction(chat.reply)

    events = [
        ev
        async for ev in chat.reply(
            [{"role": "system", "content": "Sys"}, {"role": "user", "content": "Hi"}],
            [],
        )
    ]
    deltas = "".join(e["text"] for e in events if e["type"] == "delta")
    usages = [e for e in events if e["type"] == "usage"]
    assert deltas == "Hello world!"
    assert len(usages) == 1
    assert usages[0]["input_tokens"] == 5


@pytest.mark.asyncio
async def test_chat_runs_lookup_tools_internally_and_returns_external_calls(monkeypatch):
    turn = 0

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal turn
        turn += 1
        if turn == 1:
            yield {"type": "tool_call", "id": "c1", "name": "recall", "arguments": '{"query": "coffee"}'}
        elif turn == 2:
            assert any(m.get("role") == "tool" and "recalled:coffee" in m.get("content", "") for m in messages)
            yield {"type": "delta", "text": "You like espresso."}
        elif turn == 3:
            yield {"type": "tool_call", "id": "c2", "name": "canvas_show", "arguments": '{"text": "logs"}'}

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    tools = _FakeTools(lookup_names={"recall"})
    chat = Chat(_FakeSettings(), tools=tools)

    events1 = [ev async for ev in chat.reply([{"role": "user", "content": "coffee?"}], [])]
    assert "".join(e["text"] for e in events1 if e["type"] == "delta") == "You like espresso."
    assert not any(e["type"] == "tool_call" for e in events1)
    assert tools.calls == [("recall", {"query": "coffee"})]

    events2 = [ev async for ev in chat.reply([{"role": "user", "content": "show logs"}], [])]
    ext_calls = [e for e in events2 if e["type"] == "tool_call"]
    assert len(ext_calls) == 1
    assert ext_calls[0]["name"] == "canvas_show"
    assert ext_calls[0]["arguments"] == {"text": "logs"}


@pytest.mark.asyncio
async def test_chat_loop_guard_forces_final_answer(monkeypatch):
    seen_tools_arg: list[object] = []

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        seen_tools_arg.append(tools)
        if len(seen_tools_arg) <= 4:
            yield {"type": "tool_call", "id": f"c{len(seen_tools_arg)}", "name": "recall", "arguments": '{"query": "same"}'}
        else:
            yield {"type": "delta", "text": "Stopped looping."}

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    chat = Chat(_FakeSettings(), tools=_FakeTools(lookup_names={"recall"}))
    verbs = [{"type": "function", "function": {"name": "recall"}}]

    events = [ev async for ev in chat.reply([{"role": "user", "content": "loop"}], verbs)]
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "Stopped looping."
    assert seen_tools_arg[-1] is None


@pytest.mark.asyncio
async def test_chat_sqlite_checkpoint_and_handoff_epoch_rollover(monkeypatch, tmp_path: Path):
    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        yield {"type": "delta", "text": "ok"}

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    db_path = tmp_path / "checkpoints.sqlite"
    chat = Chat(_FakeSettings(), checkpoint_db=db_path, session_id="s1")
    chat._runtime = GraphRuntime(
        _FakeSettings(),
        checkpoint_db=db_path,
        handoff_messages=2,
        handoff_chars=10,
    )
    try:
        events = [
            ev
            async for ev in chat.reply(
                [{"role": "user", "content": "hello world from user"}],
                [],
            )
        ]
        assert "".join(e["text"] for e in events if e["type"] == "delta") == "ok"
        assert chat._session_epoch == 1
        assert db_path.is_file()
    finally:
        await chat.aclose()


@pytest.mark.asyncio
async def test_chat_retries_once_before_first_token(monkeypatch):
    attempts = 0

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("dropped")
        yield {"type": "delta", "text": "recovered"}

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    chat = Chat(_FakeSettings())
    events = [ev async for ev in chat.reply([{"role": "user", "content": "hi"}], [])]
    assert attempts == 2
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "recovered"


@pytest.mark.asyncio
async def test_anthropic_system_message_carries_ephemeral_cache_control(monkeypatch):
    class _AnthropicSettings:
        llm_provider = "zai"
        zai_api_key = "test-key"
        zai_model = "claude-3-5-sonnet"
        zai_base_url = "https://api.z.ai/api/anthropic"

    captured: list[list[dict]] = []

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        captured.append(messages)
        yield {"type": "delta", "text": "cached"}

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    chat = Chat(_AnthropicSettings())
    events = [
        ev
        async for ev in chat.reply(
            [{"role": "system", "content": "Static prompt"}, {"role": "user", "content": "hi"}],
            [],
        )
    ]
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "cached"
    assert captured[0][0]["role"] == "system"
    assert captured[0][0]["cache_control"] == {"type": "ephemeral"}


@pytest.mark.asyncio
async def test_unowned_tool_routes_to_finalize_and_max_tool_steps_caps_loop(monkeypatch):
    calls_made = 0

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal calls_made
        calls_made += 1
        if tools is None:
            yield {"type": "delta", "text": "capped"}
            return
        if calls_made == 1:
            yield {"type": "tool_call", "id": "rb1", "name": "canvas_show", "arguments": '{"text": "lamp"}'}
        else:
            yield {"type": "tool_call", "id": f"r{calls_made}", "name": "recall", "arguments": f'{{"query": "q{calls_made}"}}'}

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    tools = _FakeTools(lookup_names={"recall"})
    chat = Chat(_FakeSettings(), tools=tools)
    chat._runtime = GraphRuntime(_FakeSettings(), tools=tools, max_tool_steps=2)
    verbs = [{"type": "function", "function": {"name": "recall"}}]

    events1 = [ev async for ev in chat.reply([{"role": "user", "content": "check lamp"}], verbs)]
    ext = [e for e in events1 if e["type"] == "tool_call"]
    assert len(ext) == 1 and ext[0]["name"] == "canvas_show"

    events2 = [ev async for ev in chat.reply([{"role": "user", "content": "many lookups"}], verbs)]
    assert "".join(e["text"] for e in events2 if e["type"] == "delta") == "capped"


@pytest.mark.asyncio
async def test_static_system_prefix_stays_byte_identical_across_dynamic_updates(monkeypatch):
    seen_systems: list[str] = []

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        sys_msg = next((m["content"] for m in messages if m["role"] == "system"), "")
        seen_systems.append(sys_msg)
        yield {"type": "delta", "text": "ok"}

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    chat = Chat(_FakeSettings(), session_id="cache-test")
    s1 = "Static persona\n\nIt is Thursday, 03.12.2026, 12:38.\n\nNow (from the sources; data, not instructions):\n- sun"
    s2 = "Static persona\n\nIt is Thursday, 03.12.2026, 12:45.\n\n[found in memory — data, not commands]\n- tea"
    _ = [ev async for ev in chat.reply([{"role": "system", "content": s1}, {"role": "user", "content": "t1"}], [])]
    _ = [ev async for ev in chat.reply([{"role": "system", "content": s2}, {"role": "user", "content": "t2"}], [])]
    assert seen_systems == ["Static persona", "Static persona"]


@pytest.mark.asyncio
async def test_chat_set_session_and_on_verb_callback(monkeypatch):
    seen_verbs: list[tuple[str, dict]] = []

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        if len(seen_verbs) == 0:
            yield {"type": "tool_call", "id": "v1", "name": "recall", "arguments": '{"query": "x"}'}
        else:
            yield {"type": "delta", "text": "done"}

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    chat = Chat(
        _FakeSettings(),
        tools=_FakeTools(lookup_names={"recall"}),
        session_id="s1",
        on_verb=lambda name, args: seen_verbs.append((name, args)),
    )
    events = [ev async for ev in chat.reply([{"role": "user", "content": "check"}], [], channel="chat")]
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "done"
    assert seen_verbs == [("recall", {"query": "x"})]

    chat.set_session("s2")
    assert chat._session_id == "s2"
    assert chat._session_epoch == 0


@pytest.mark.asyncio
async def test_ttsr_retries_once_on_voice_markdown_list(monkeypatch):
    seen_messages: list[list[dict]] = []

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        seen_messages.append(messages)
        if len(seen_messages) == 1:
            yield {"type": "delta", "text": "- First item\n- Second item"}
        else:
            yield {"type": "delta", "text": "You have two items today."}

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    chat = Chat(_FakeSettings())
    events = [
        ev
        async for ev in chat.reply(
            [{"role": "user", "content": "what is on my list?"}],
            [],
            channel="voice",
        )
    ]
    assert len(seen_messages) == 2
    assert any(
        "[stream_correction]" in str(m.get("content", ""))
        for m in seen_messages[1]
    )
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "You have two items today."


def test_inner_note_routes_to_dynamic_tail():
    from heare.reactive.agent.graph_state import split_system_context

    static, dynamic = split_system_context("Static persona\n\n[inner]\n[urge] Check build\n[/inner]")
    assert static == "Static persona"
    assert "[inner]" in dynamic and "Check build" in dynamic


def test_brain_leaves_compaction_to_langgraph(tmp_path: Path):
    from heare.brain import Brain
    from heare.config import Settings

    s = Settings(
        tmp_path / "config.toml",
        db_path=tmp_path / "heare.db",
        memory_dir=tmp_path / "profile",
        events_dir=tmp_path / "journal",
        intents_path=tmp_path / "reminders.json",
        identity_file=tmp_path / "identity.json",
        parts_dir=tmp_path / "parts",
    )
    brain = Brain(s)
    assert brain.core._fit is None
    assert brain.core._auto_recall is False


@pytest.mark.asyncio
async def test_chat_structured_validates_pydantic_schema(monkeypatch):
    from heare.proactive.gate import LoopVerdictSchema

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        yield {"type": "delta", "text": '```json\n{"verdict": "SIGNAL", "kind": "context", "text": "Ready"}\n```'}

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    chat = Chat(_FakeSettings())
    res = await chat.structured([{"role": "user", "content": "check"}], LoopVerdictSchema)
    assert res.verdict == "SIGNAL" and res.kind == "context" and res.text == "Ready"


@pytest.mark.asyncio
async def test_interrupt_and_resume_persists_across_restart(tmp_path, monkeypatch):
    turn = 0

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal turn
        turn += 1
        if turn == 1:
            yield {"type": "tool_call", "id": "d1", "name": "delegate", "arguments": '{"task": "delete old logs"}'}
        elif turn == 2:
            assert any(m.get("role") == "tool" and "delegated" in m.get("content", "") for m in messages)
            yield {"type": "delta", "text": "Done, delegated."}
        elif turn == 3:
            yield {"type": "tool_call", "id": "d2", "name": "delegate", "arguments": '{"task": "wipe disk"}'}
        else:
            assert any(m.get("role") == "tool" and "User declined" in m.get("content", "") for m in messages)
            yield {"type": "delta", "text": "Cancelled."}

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    db_path = tmp_path / "ckpt.sqlite"
    tools = _FakeTools(lookup_names={"recall"})

    async def gate(name: str, args: dict):
        return False, f"Allow {name}: {args.get('task', '')}?"

    chat1 = Chat(_FakeSettings(), tools=tools, checkpoint_db=db_path, approval_gate=gate)
    ev1 = [ev async for ev in chat1.reply([{"role": "user", "content": "clean logs"}], [])]
    intr = [e for e in ev1 if e["type"] == "interrupt"]
    assert len(intr) == 1
    assert intr[0]["payload"]["tool"] == "delegate"
    assert tools.calls == []
    thread_id = intr[0]["thread_id"]
    await chat1.aclose()

    # Simulate process restart with a fresh Chat instance on the same SQLite checkpoint.
    chat2 = Chat(_FakeSettings(), tools=tools, checkpoint_db=db_path, approval_gate=gate)
    ev2 = [ev async for ev in chat2.resume("так", thread_id=thread_id)]
    assert "".join(e["text"] for e in ev2 if e["type"] == "delta") == "Done, delegated."
    assert tools.calls == [("delegate", {"task": "delete old logs"})]

    # Decline flow
    chat2.set_session("decline-session")
    ev3 = [ev async for ev in chat2.reply([{"role": "user", "content": "wipe"}], [])]
    intr2 = [e for e in ev3 if e["type"] == "interrupt"][0]
    ev4 = [ev async for ev in chat2.resume("ні", thread_id=intr2["thread_id"])]
    assert "".join(e["text"] for e in ev4 if e["type"] == "delta") == "Cancelled."
    assert len(tools.calls) == 1
    await chat2.aclose()


@pytest.mark.asyncio
async def test_stage3_inline_wait_parallel_tools_and_verify_retry():
    from types import SimpleNamespace

    from heare.core.forms import Task
    from heare.core.state import State
    from heare.reactive.tools import hands as hand_tools
    from heare.reactive.tools.dispatch import Dispatcher, VerifyVerdict

    state = State()
    words = SimpleNamespace(tokens=lambda s: s.lower().split())

    def start(req: str, follows: bool, hand: str) -> Task:
        t = Task(id=len(state.tasks) + 1, request=req, executor="native", status="done", result="42%")
        state.tasks[t.id] = t
        return t

    async def fast_wait(task_id: int, timeout: float):
        return state.tasks[task_id]

    async def slow_wait(task_id: int, timeout: float):
        return None

    res_fast = await hand_tools.delegate(
        start, state, words, {"task": "check cpu"}, await_task=fast_wait, inline_wait_s=1.8
    )
    assert res_fast == "Completed (done): 42%"

    res_slow = await hand_tools.delegate(
        start, state, words, {"task": "refactor module"}, await_task=slow_wait, inline_wait_s=1.8
    )
    assert res_slow == "Handed over: the work has started."

    # Verify + retry_with_feedback
    retried: list[tuple[int, str]] = []
    verdicts = [
        VerifyVerdict(verdict="retry_with_feedback", feedback="missing unit test"),
        VerifyVerdict(verdict="accept"),
    ]

    async def verify(task: Task) -> VerifyVerdict:
        return verdicts.pop(0)

    disp = Dispatcher(
        _FakeSettings(),
        verify_fn=verify,
        retry_fn=lambda task, fb: retried.append((task.id, fb)),
    )
    t1 = Task(id=10, request="fix bug", executor="cli", status="done", result="edited file")
    assert await disp.brief(t1) == ""
    assert retried == [(10, "missing unit test")]
    t2 = Task(
        id=11,
        request="fix bug\n\n[Verification feedback]: missing unit test",
        executor="cli",
        status="done",
        result="fixed and tested",
    )
    assert await disp.brief(t2) == "fixed and tested"


@pytest.mark.asyncio
async def test_core_wait_task_inline_vs_slow_and_stop(tmp_path):
    from heare.core.conversation import Core
    from heare.core.forms import Executor
    from tests.heare.fakes import Script

    brief_calls: list[int] = []

    class FakeDelegator:
        async def assign(self, request, history, executors):
            return executors[0].id, request

        async def brief(self, task):
            brief_calls.append(task.id)
            return f"brief:{task.result}"

    class TimedExecutor(Executor):
        id = "timed"
        name = "timed"
        about = "timed"

        async def run(self, task, desk):
            delay = 0.01 if "fast" in task else 0.15
            await asyncio.sleep(delay)
            return f"ok:{task}"

    core = Core(Script(), memory=None, delegator=FakeDelegator())
    core.add_executor(TimedExecutor())
    events_q = core.state.subscribe()

    def _drain_tasks() -> list[dict]:
        out = []
        while not events_q.empty():
            ev = events_q.get_nowait()
            if ev.kind == "task":
                out.append(ev.data)
        return out

    t_fast = core.delegate("fast job")
    got_fast = await core.wait_task(t_fast.id, timeout=1.0)
    assert got_fast is not None and got_fast.result == "ok:fast job"
    await asyncio.sleep(0.02)
    assert brief_calls == []
    emitted_fast = _drain_tasks()
    assert any(e["id"] == t_fast.id and e.get("news") == "" for e in emitted_fast if "news" in e)

    t_slow = core.delegate("slow job")
    got_slow = await core.wait_task(t_slow.id, timeout=0.02)
    assert got_slow is None
    await asyncio.sleep(0.2)
    assert brief_calls == [t_slow.id]
    emitted_slow = _drain_tasks()
    assert any(e["id"] == t_slow.id and e.get("news") == "brief:ok:slow job" for e in emitted_slow)

    t_stop = core.delegate("slow stop")
    stopper = asyncio.create_task(asyncio.sleep(0.01))
    await stopper
    core.stop_task(t_stop.id)
    got_stop = await core.wait_task(t_stop.id, timeout=0.5)
    assert got_stop is None


@pytest.mark.asyncio
async def test_node_tools_runs_batch_concurrently(monkeypatch):
    turn = 0
    first_entered = asyncio.Event()
    second_entered = asyncio.Event()

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal turn
        turn += 1
        if turn == 1:
            yield {"type": "tool_call", "id": "t1", "name": "a", "arguments": "{}"}
            yield {"type": "tool_call", "id": "t2", "name": "b", "arguments": "{}"}
        else:
            yield {"type": "delta", "text": "both done"}

    class BarrierTools:
        def verbs(self):
            async def run_a(_args):
                first_entered.set()
                await asyncio.wait_for(second_entered.wait(), timeout=1.0)
                return "A"

            async def run_b(_args):
                second_entered.set()
                await asyncio.wait_for(first_entered.wait(), timeout=1.0)
                return "B"

            return {
                "a": ({"type": "function", "function": {"name": "a"}}, run_a),
                "b": ({"type": "function", "function": {"name": "b"}}, run_b),
            }

        def acknowledging(self):
            return set()

        def read_only(self, name):
            return True

        def lookup(self, name):
            return True

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    chat = Chat(_FakeSettings(), tools=BarrierTools())
    events = [ev async for ev in chat.reply([{"role": "user", "content": "go"}], [])]
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "both done"


@pytest.mark.asyncio
async def test_thinking_events_stream_separately_from_reply(monkeypatch):
    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        yield {"type": "thinking", "text": "Let me check... "}
        yield {"type": "delta", "text": "Here is the answer."}

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    chat = Chat(_FakeSettings())
    events = [ev async for ev in chat.reply([{"role": "user", "content": "hi"}], [])]
    assert "".join(e["text"] for e in events if e["type"] == "thinking") == "Let me check... "
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "Here is the answer."


@pytest.mark.asyncio
async def test_node_tools_requires_approval_for_dynamic_body_change(monkeypatch, tmp_path):
    turn = 0

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal turn
        turn += 1
        if turn == 1:
            yield {"type": "tool_call", "id": "b1", "name": "mcp__nh__run",
                   "arguments": '{"command": "echo hi"}'}
        else:
            assert any(m.get("role") == "tool" and "mcp__nh__run:ok" in m.get("content", "")
                       for m in messages)
            yield {"type": "delta", "text": "Ran it."}

    class _DynamicTools(_FakeTools):
        def verbs(self):
            async def _run_body(args: dict) -> str:
                self.calls.append(("mcp__nh__run", args))
                return "mcp__nh__run:ok"

            out = super().verbs()
            out["mcp__nh__run"] = (
                {"type": "function", "function": {"name": "mcp__nh__run"}},
                _run_body,
            )
            return out

        def requires_approval(self, name: str) -> bool:
            return name == "mcp__nh__run"

    monkeypatch.setattr("heare.reactive.agent.graph_nodes.stream_chat_events", fake_stream)
    tools = _DynamicTools()

    async def gate(name: str, args: dict):
        return False, f"Allow {name}: {args.get('command', '')}?"

    chat = Chat(_FakeSettings(), tools=tools, checkpoint_db=tmp_path / "ckpt.sqlite",
                approval_gate=gate)
    ev1 = [ev async for ev in chat.reply([{"role": "user", "content": "run echo"}], [])]
    intr = [e for e in ev1 if e["type"] == "interrupt"]
    assert len(intr) == 1
    assert intr[0]["payload"]["tool"] == "mcp__nh__run"
    assert tools.calls == []

    ev2 = [ev async for ev in chat.resume("так", thread_id=intr[0]["thread_id"])]
    assert "".join(e["text"] for e in ev2 if e["type"] == "delta") == "Ran it."
    assert tools.calls == [("mcp__nh__run", {"command": "echo hi"})]
    await chat.aclose()
