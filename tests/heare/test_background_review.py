"""Tests for async background review (``heare.reactive.agent.background_review``)."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from pathlib import Path

import pytest

from heare.config import Settings
from heare.reactive.agent.background_review import (
    BACKGROUND_REVIEW_TOOLS,
    BackgroundReviewCoordinator,
    _COMBINED_REVIEW_PROMPT,
    _DO_NOT_CAPTURE_BLOCK,
    _LESSON_LAYER_BLOCK,
    _MEMORY_REVIEW_PROMPT,
    _MEMORY_ROUTING_BLOCK,
    _SKILL_REVIEW_PROMPT,
    clone_review_messages,
    select_review_prompt,
)
from heare.reactive.agent.chat import Chat
from heare.reactive.tools.memory import MemoryTool
from heare.reactive.tools.toolbox import Toolbox
from tests.heare.fakes import Notebook
from tests.heare.plugin_support import boot_plugin_features


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        path=tmp_path / "config.toml",
        memory_dir=tmp_path / "memory",
        deepseek_api_key="test-key",
    )


class _FakeProfile:
    def get(self, target: str) -> str:
        return ""

    def set(self, target: str, text: str) -> None:
        pass


class _FakeFacts:
    def add(self, text: str) -> None:
        pass


class _SkillsService:
    def __init__(self, root: Path) -> None:
        self._root = root

    async def run(self, arguments: dict) -> str:
        from heare.reactive.tools import skills

        return await skills.run(self._root, arguments)


class _DelegateService:
    async def run(
        self, tasks: list[str], *, profile: str = "work", background: bool = False
    ) -> str:
        return "ok"


async def _toolbox(tmp_path: Path) -> Toolbox:
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    notebook = Notebook()
    box = Toolbox()
    await boot_plugin_features(
        box,
        tmp_path,
        ("session_search", "memory", "skills", "delegate"),
        {
            "memory": notebook,
            "memory_tool": MemoryTool(_FakeProfile(), _FakeFacts()),
            "skills": _SkillsService(skills_dir),
            "delegate": _DelegateService(),
        },
    )
    return box


def test_prompt_selection_and_blocks():
    assert _MEMORY_ROUTING_BLOCK in _MEMORY_REVIEW_PROMPT
    assert _MEMORY_ROUTING_BLOCK in _COMBINED_REVIEW_PROMPT
    assert _LESSON_LAYER_BLOCK in _SKILL_REVIEW_PROMPT
    assert _LESSON_LAYER_BLOCK in _COMBINED_REVIEW_PROMPT
    assert _DO_NOT_CAPTURE_BLOCK in _SKILL_REVIEW_PROMPT
    assert _DO_NOT_CAPTURE_BLOCK in _COMBINED_REVIEW_PROMPT

    assert select_review_prompt(review_memory=True, review_skills=False) == _MEMORY_REVIEW_PROMPT
    assert select_review_prompt(review_memory=False, review_skills=True) == _SKILL_REVIEW_PROMPT
    assert select_review_prompt(review_memory=True, review_skills=True) == _COMBINED_REVIEW_PROMPT

    focused = select_review_prompt(
        review_memory=False, review_skills=True, focus="capture deploy workflow"
    )
    assert focused.startswith(_SKILL_REVIEW_PROMPT)
    assert "Focus specifically on: capture deploy workflow" in focused

    # Memory routing uses real heare targets, not invalid target='memory'.
    for target in ("target='user'", "target='threads'", "target='goals'", "target='facts'"):
        assert target in _MEMORY_ROUTING_BLOCK
    assert "target='memory'" not in _MEMORY_ROUTING_BLOCK

    # Skill review prompts use real skills tool actions and mention locked+pinned protection.
    for prompt in (_SKILL_REVIEW_PROMPT, _COMBINED_REVIEW_PROMPT):
        assert 'skills(action="read"' in prompt
        assert 'skills(action="list")' in prompt
        assert 'skills(action="create"' in prompt
        assert 'skills(action="patch"' in prompt
        assert 'skills(action="write_file"' in prompt
        assert "locked" in prompt and "pinned" in prompt
        for stale in ("skill_view", "skills_list", "skill_manage"):
            assert stale not in prompt


def test_clone_review_messages_isolated_from_live_nested_messages():
    original = [
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "answer"}],
            "tool_calls": [
                {
                    "id": "call-1",
                    "function": {"name": "read_file", "arguments": '{"path":"x"}'},
                }
            ],
        }
    ]
    snapshot = clone_review_messages(original)
    snapshot[0]["content"][0]["text"] = "review mutation"
    snapshot[0]["tool_calls"][0]["function"]["arguments"] = "{}"
    snapshot.append({"role": "user", "content": "extra"})

    assert len(original) == 1
    assert original[0]["content"][0]["text"] == "answer"
    assert original[0]["tool_calls"][0]["function"]["arguments"] == '{"path":"x"}'


@pytest.mark.asyncio
async def test_toolbox_view_whitelist_restricts_verbs_and_call(tmp_path: Path):
    box = await _toolbox(tmp_path)
    full_names = set(box.verbs())
    assert {"memory", "skills", "session_search", "delegate_task"}.issubset(full_names)

    restricted = box.view(whitelist=BACKGROUND_REVIEW_TOOLS)
    assert set(restricted.verbs()) == BACKGROUND_REVIEW_TOOLS

    blocked = await restricted.call("delegate_task", {"tasks": ["x"]})
    assert "not allowed" in blocked

    listed = await restricted.call("skills", {"action": "list"})
    assert "not allowed" not in listed


@pytest.mark.asyncio
async def test_coordinator_runs_with_restricted_tools_context_and_no_ui(
    tmp_path: Path, monkeypatch
):
    seen_tools: list[set[str]] = []
    seen_prompts: list[str] = []
    ctx_events: list[str] = []
    ui_events: list[str] = []

    @contextmanager
    def fake_ctx():
        ctx_events.append("enter")
        try:
            yield
        finally:
            ctx_events.append("exit")

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        seen_tools.append({t["function"]["name"] for t in (tools or [])})
        seen_prompts.append(messages[-1]["content"])
        yield {"type": "delta", "text": "Nothing to save."}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    box = await _toolbox(tmp_path)
    coord = BackgroundReviewCoordinator()
    live_messages = [{"role": "user", "content": "hello"}]
    task = coord.spawn(
        settings=_settings(tmp_path),
        messages_snapshot=live_messages,
        tools=box,
        review_memory=True,
        review_skills=True,
        session_id="s-1",
        review_context_factory=fake_ctx,
    )
    assert task is not None
    assert coord.active is True
    # Second spawn while active is ignored
    assert (
        coord.spawn(
            settings=_settings(tmp_path),
            messages_snapshot=live_messages,
            tools=box,
            review_memory=True,
        )
        is None
    )

    await task
    assert coord.active is False
    assert seen_tools == [set(BACKGROUND_REVIEW_TOOLS)]
    assert seen_prompts == [_COMBINED_REVIEW_PROMPT]
    assert ctx_events == ["enter", "exit"]
    assert ui_events == []
    assert live_messages == [{"role": "user", "content": "hello"}]


@pytest.mark.asyncio
async def test_live_turn_preempts_active_background_review(tmp_path: Path, monkeypatch):
    review_entered = asyncio.Event()
    review_cancelled = asyncio.Event()
    live_called = asyncio.Event()
    order: list[str] = []

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        last_user = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        if "Review the conversation above" in last_user:
            order.append("review_enter")
            review_entered.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                order.append("review_cancelled")
                review_cancelled.set()
                raise
            yield {"type": "delta", "text": "unreachable"}
        else:
            order.append("live_turn")
            if review_entered.is_set():
                assert review_cancelled.is_set()
                live_called.set()
            yield {"type": "delta", "text": "live answer"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    box = await _toolbox(tmp_path)
    chat = Chat(
        _settings(tmp_path),
        tools=box,
        memory_nudge_interval=1,
        skill_nudge_interval=10,
    )
    verbs = [schema for schema, _fn in box.verbs().values()]

    # Turn 1 spawns background review
    async for _ev in chat.reply([{"role": "user", "content": "turn 1"}], verbs):
        pass
    await asyncio.wait_for(review_entered.wait(), timeout=2.0)

    # Turn 2 preempts background review before calling the model for the live turn
    async for _ev in chat.reply([{"role": "user", "content": "turn 2"}], verbs):
        pass
    await asyncio.wait_for(live_called.wait(), timeout=2.0)
    await chat.aclose()

    assert order == ["live_turn", "review_enter", "review_cancelled", "live_turn"]


@pytest.mark.asyncio
async def test_preemption_timeout_preserves_foreground_priority(tmp_path: Path, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def wedged_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        entered.set()
        while not release.is_set():
            try:
                await asyncio.wait_for(release.wait(), timeout=0.05)
            except asyncio.CancelledError:
                # Simulate a wedged task that suppresses cancellation briefly
                await asyncio.sleep(0.2)
                return
        yield {"type": "delta", "text": "done"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", wedged_stream)

    coord = BackgroundReviewCoordinator(cancel_timeout=0.02)
    box = await _toolbox(tmp_path)
    task = coord.spawn(
        settings=_settings(tmp_path),
        messages_snapshot=[{"role": "user", "content": "hi"}],
        tools=box,
        review_memory=True,
    )
    assert task is not None
    await asyncio.wait_for(entered.wait(), timeout=2.0)

    await coord.cancel()
    release.set()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_background_reply_skips_review_counters_and_spawn(tmp_path: Path, monkeypatch):
    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        yield {"type": "delta", "text": "bg done"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    box = await _toolbox(tmp_path)
    chat = Chat(
        _settings(tmp_path),
        tools=box,
        memory_nudge_interval=1,
        skill_nudge_interval=1,
    )
    spawns: list[dict] = []
    monkeypatch.setattr(chat, "_spawn_background_review", lambda **kw: spawns.append(kw))

    async for _ev in chat.reply(
        [{"role": "user", "content": "internal"}], [], is_background=True
    ):
        pass

    assert chat._turns_since_memory == 0
    assert chat._iters_since_skill == 0
    assert spawns == []
