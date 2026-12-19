"""Tests for review cadence signals (``heare.reactive.agent.review_signals``)."""

from __future__ import annotations

import pickle
from pathlib import Path
from types import SimpleNamespace

import pytest

from heare.config import Settings
from heare.core.state import State
from heare.reactive.agent.chat import Chat
from heare.reactive.agent.review_signals import (
    ReviewSignals,
    background_review_enabled,
    build_review_signals,
    memory_review_due,
    skill_review_due,
)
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


async def _toolbox(tmp_path: Path) -> Toolbox:
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    box = Toolbox(
        profile=_FakeProfile(),
        facts=_FakeFacts(),
    )
    await boot_plugin_features(
        box,
        tmp_path,
        ("memory", "skills"),
        {
            "memory_tool": box._memory_tool,
            "skills": _SkillsService(skills_dir),
        },
    )
    return box


def test_review_signals_is_read_only_and_picklable():
    sig = ReviewSignals(
        tool_iterations_since_skill_review=2,
        user_turns_since_memory_review=1,
        skill_review_due=True,
        memory_review_due=False,
        background_review_enabled=True,
        skill_nudge_interval=2,
        memory_nudge_interval=10,
    )
    with pytest.raises(TypeError, match="read-only"):
        sig["skill_review_due"] = False
    with pytest.raises(TypeError, match="read-only"):
        del sig["skill_review_due"]
    with pytest.raises(TypeError, match="read-only"):
        sig.update({"skill_review_due": False})
    with pytest.raises(TypeError, match="read-only"):
        sig.pop("skill_review_due")
    with pytest.raises(TypeError, match="read-only"):
        sig.clear()

    restored = pickle.loads(pickle.dumps(sig))
    assert isinstance(restored, ReviewSignals)
    assert dict(restored) == dict(sig)


def test_due_checks_and_delegate_suppression():
    agent = SimpleNamespace(
        _turns_since_memory=3,
        _iters_since_skill=4,
        memory_nudge_interval=3,
        skill_nudge_interval=4,
        skip_background_review=False,
        background_review_enabled=True,
        valid_tool_names={"memory", "skills"},
    )
    assert memory_review_due(agent) is True
    assert skill_review_due(agent) is True
    assert background_review_enabled(agent) is True

    agent._delegate_depth = 1
    assert background_review_enabled(agent) is False

    agent._delegate_depth = 0
    agent.valid_tool_names = set()
    assert memory_review_due(agent) is False
    assert skill_review_due(agent) is False

    snap = build_review_signals(agent, memory_review_due=False, skill_review_due=False)
    assert snap["user_turns_since_memory_review"] == 3
    assert snap["tool_iterations_since_skill_review"] == 4
    assert snap["background_review_enabled"] is True


@pytest.mark.asyncio
async def test_cadence_counters_across_turns_and_tool_iterations(tmp_path: Path, monkeypatch):
    scripts = [
        [[{"type": "delta", "text": "reply 1"}]],
        [
            [{"type": "tool_call", "id": "c1", "name": "skills", "arguments": '{"action":"list"}'}],
            [{"type": "tool_call", "id": "c2", "name": "skills", "arguments": '{"action":"list"}'}],
            [{"type": "delta", "text": "reply 2"}],
        ],
        [[{"type": "delta", "text": "reply 3"}]],
        [[{"type": "delta", "text": "reply 4"}]],
    ]
    flat = [step for turn in scripts for step in turn]

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        for ev in flat.pop(0):
            yield ev

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    box = await _toolbox(tmp_path)
    chat = Chat(
        _settings(tmp_path),
        tools=box,
        memory_nudge_interval=2,
        skill_nudge_interval=2,
    )
    spawns: list[dict | None] = []

    def record_spawn(**kw):
        spawns.append(kw)
        return None

    monkeypatch.setattr(chat, "_spawn_background_review", record_spawn)
    verbs = [schema for schema, _fn in box.verbs().values()]

    snapshots: list[dict[str, int]] = []
    for idx in range(4):
        before = len(spawns)
        async for _ev in chat.reply([{"role": "user", "content": f"turn {idx}"}], verbs):
            pass
        if len(spawns) == before:
            spawns.append(None)
        snapshots.append(
            {
                "turns": chat._turns_since_memory,
                "iters": chat._iters_since_skill,
            }
        )

    assert flat == []
    # Turn 0: 1 turn, 1 iter -> neither due
    assert snapshots[0] == {"turns": 1, "iters": 1}
    assert spawns[0] is None
    # Turn 1: 2 turns (memory due -> reset to 0), 1 + 3 = 4 iters (skill due -> reset to 0)
    assert snapshots[1] == {"turns": 0, "iters": 0}
    assert spawns[1] is not None
    assert spawns[1]["review_memory"] is True
    assert spawns[1]["review_skills"] is True
    # Turn 2: 1 turn, 1 iter -> neither due
    assert snapshots[2] == {"turns": 1, "iters": 1}
    assert spawns[2] is None
    # Turn 3: 2 turns (memory due -> reset), 2 iters (skill due -> reset)
    assert snapshots[3] == {"turns": 0, "iters": 0}
    assert spawns[3] is not None


@pytest.mark.asyncio
async def test_skill_write_resets_iters_since_skill(tmp_path: Path, monkeypatch):
    steps = [
        [
            {
                "type": "tool_call",
                "id": "c1",
                "name": "skills",
                "arguments": '{"action":"create","name":"deploy-flow","description":"Deploy","body":"# Steps\\n1. Run"}',
            }
        ],
        [{"type": "delta", "text": "Skill created."}],
    ]

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        for ev in steps.pop(0):
            yield ev

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    box = await _toolbox(tmp_path)
    chat = Chat(
        _settings(tmp_path),
        tools=box,
        memory_nudge_interval=10,
        skill_nudge_interval=10,
    )
    chat._iters_since_skill = 7
    verbs = [schema for schema, _fn in box.verbs().values()]

    async for _ev in chat.reply([{"role": "user", "content": "save skill"}], verbs):
        pass

    # Iteration 1 incremented 7 -> 8, then skills(action="create") reset to 0,
    # then iteration 2 (final text) incremented 0 -> 1.
    assert chat._iters_since_skill == 1


@pytest.mark.asyncio
async def test_skip_and_disabled_flags(tmp_path: Path, monkeypatch):
    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        yield {"type": "delta", "text": "ok"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    box = await _toolbox(tmp_path)
    verbs = [schema for schema, _fn in box.verbs().values()]

    skipped = Chat(
        _settings(tmp_path),
        tools=box,
        memory_nudge_interval=1,
        skill_nudge_interval=1,
        skip_background_review=True,
    )
    spawns: list[dict] = []
    monkeypatch.setattr(skipped, "_spawn_background_review", lambda **kw: spawns.append(kw))
    async for _ev in skipped.reply([{"role": "user", "content": "hi"}], verbs):
        pass
    assert skipped._turns_since_memory == 0
    assert spawns == []

    disabled = Chat(
        _settings(tmp_path),
        tools=box,
        memory_nudge_interval=1,
        skill_nudge_interval=1,
        background_review_enabled=False,
    )
    monkeypatch.setattr(disabled, "_spawn_background_review", lambda **kw: spawns.append(kw))
    async for _ev in disabled.reply([{"role": "user", "content": "hi"}], verbs):
        pass
    assert disabled._turns_since_memory == 0
    assert disabled._iters_since_skill == 0
    assert spawns == []
