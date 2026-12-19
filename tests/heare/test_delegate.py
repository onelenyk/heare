"""Unit tests for 1-level sub-agent delegation (``Delegator`` and ``delegate_task``)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from heare.config import Settings
from heare.core.state import State
from heare.reactive.agent.delegate import DEFAULT_PROFILES, DelegateProfile, Delegator
from heare.reactive.agent.run_store import RunStore
from heare.reactive.tools.toolbox import Toolbox
from tests.heare.fakes import Notebook
from tests.heare.plugin_support import boot_plugin_features


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        path=tmp_path / "config.toml",
        memory_dir=tmp_path / "memory",
        deepseek_api_key="test-key",
    )


class _Bodies:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def skilled(self) -> dict:
        return {
            "native-hands@host": {
                "name": "native hands",
                "skills": [
                    {"name": "read_file", "effect": "read", "tier": "read"},
                    {"name": "write_file", "effect": "change", "tier": "write"},
                ],
            }
        }

    async def call(self, pid: str, name: str, args: dict) -> dict:
        self.calls.append((pid, name, args))
        return {"ok": True, "result": "ok"}


def test_default_profiles_and_register_profile(tmp_path: Path):
    assert set(DEFAULT_PROFILES) == {"work", "research"}
    assert DEFAULT_PROFILES["work"].toolset == "work"
    assert DEFAULT_PROFILES["work"].max_steps == 20
    assert DEFAULT_PROFILES["research"].toolset == "research"
    assert DEFAULT_PROFILES["research"].max_steps == 8

    box = Toolbox()
    delegator = Delegator(_settings(tmp_path), box)
    custom = DelegateProfile(
        name="audit",
        toolset="research",
        system_prompt="Audit carefully.",
        max_steps=5,
        role_model_key="research",
    )
    delegator.register_profile(custom)
    assert delegator._profiles["audit"] is custom


@pytest.mark.asyncio
async def test_delegator_sync_single_and_toolset_isolation(tmp_path: Path, monkeypatch):
    seen_calls: list[tuple[list[dict], list[str]]] = []

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        seen_calls.append(
            (list(messages), [t["function"]["name"] for t in (tools or [])])
        )
        yield {"type": "delta", "text": "Edited file and verified tests."}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    store = RunStore(tmp_path / "runs.db")
    bodies = _Bodies()
    box = Toolbox(bodies=lambda: bodies)
    delegator = Delegator(
        _settings(tmp_path),
        box,
        store=lambda: store,
        parent_run_id=lambda: "parent:0",
        session_id=lambda: "sess-1",
    )
    # Boot the delegate feature with the real delegator to confirm children
    # never receive delegate_task in their isolated toolsets.
    await boot_plugin_features(
        box, tmp_path, ("delegate",), {"delegate": delegator}
    )
    assert "delegate_task" in box.verbs(toolset="voice")

    result = await delegator.run(["Fix bug in calc.py"], profile="work")
    assert result == "Edited file and verified tests."
    assert len(seen_calls) == 1
    msgs, tool_names = seen_calls[0]
    assert msgs[0]["role"] == "system"
    assert "delegate_task" not in tool_names
    assert "mcp__native_hands__write_file" in tool_names

    runs = store.children("parent:0")
    assert len(runs) == 1
    assert runs[0].role == "work"
    assert runs[0].state == "done"
    assert runs[0].workspace == "work"
    assert runs[0].result == {"summary": "Edited file and verified tests."}


@pytest.mark.asyncio
async def test_delegator_sync_parallel_tasks(tmp_path: Path, monkeypatch):
    seen_tasks: list[str] = []

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        user_msg = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        seen_tasks.append(user_msg)
        tool_names = [t["function"]["name"] for t in (tools or [])]
        assert "delegate_task" not in tool_names
        assert "mcp__native_hands__write_file" not in tool_names
        assert "mcp__native_hands__read_file" in tool_names
        await asyncio.sleep(0.01)
        yield {"type": "delta", "text": f"Found: {user_msg}"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    store = RunStore(tmp_path / "runs.db")
    box = Toolbox(bodies=lambda: _Bodies())
    delegator = Delegator(
        _settings(tmp_path),
        box,
        store=lambda: store,
        parent_run_id=lambda: "parent:1",
    )

    out = await delegator.run(
        ["Inspect auth", "Inspect routes", "Inspect tests"],
        profile="research",
    )
    assert set(seen_tasks) == {"Inspect auth", "Inspect routes", "Inspect tests"}
    assert "### Task 1: Inspect auth\nFound: Inspect auth" in out
    assert "### Task 2: Inspect routes\nFound: Inspect routes" in out
    assert "### Task 3: Inspect tests\nFound: Inspect tests" in out
    runs = store.children("parent:1")
    assert len(runs) == 3
    assert all(r.state == "done" and r.role == "research" for r in runs)


@pytest.mark.asyncio
async def test_delegator_background_announces_and_cleans_up(tmp_path: Path, monkeypatch):
    gate = asyncio.Event()
    announced: list[tuple[str, str]] = []

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        await gate.wait()
        yield {"type": "delta", "text": "Background research complete."}

    async def fake_announce(profile: str, summary: str) -> None:
        announced.append((profile, summary))

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    store = RunStore(tmp_path / "runs.db")
    box = Toolbox()
    delegator = Delegator(
        _settings(tmp_path),
        box,
        store=lambda: store,
        announce=fake_announce,
    )

    msg = await delegator.run(["Check dependency tree"], profile="research", background=True)
    assert msg.startswith("Started background research task (del-research-")
    assert msg.endswith("). I will report back when it finishes.")
    assert len(delegator._tasks) == 1

    gate.set()
    await asyncio.gather(*list(delegator._tasks.values()))

    assert delegator._tasks == {}
    assert announced == [("research", "Background research complete.")]


@pytest.mark.asyncio
async def test_delegator_interrupt_marks_run_stopped(tmp_path: Path, monkeypatch):
    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        yield {
            "type": "tool_call",
            "id": "call_1",
            "name": "mcp__native_hands__write_file",
            "arguments": '{"path": "a.txt", "content": "hi"}',
        }

    async def deny_gate(name: str, args: dict) -> tuple[bool, str]:
        return False, "denied by policy"

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    store = RunStore(tmp_path / "runs.db")
    box = Toolbox(bodies=lambda: _Bodies())
    delegator = Delegator(
        _settings(tmp_path),
        box,
        store=lambda: store,
        parent_run_id=lambda: "parent:int",
        approval_gate=deny_gate,
    )

    out = await delegator.run(["Write a.txt"], profile="work")
    assert "Stopped:" in out
    [run] = store.children("parent:int")
    assert run.state == "stopped"


@pytest.mark.asyncio
async def test_delegator_validation_and_stop_all(tmp_path: Path, monkeypatch):
    started = asyncio.Event()

    async def slow_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        started.set()
        await asyncio.sleep(60)
        yield {"type": "delta", "text": "never"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", slow_stream)

    store = RunStore(tmp_path / "runs.db")
    box = Toolbox()
    delegator = Delegator(
        _settings(tmp_path),
        box,
        store=lambda: store,
        parent_run_id=lambda: "parent:stop",
    )

    with pytest.raises(ValueError, match="Unknown delegate profile"):
        await delegator.run(["do something"], profile="nonexistent")

    with pytest.raises(ValueError, match="1 to 3"):
        await delegator.run([], profile="work")

    with pytest.raises(ValueError, match="1 to 3"):
        await delegator.run(["a", "b", "c", "d"], profile="work")

    with pytest.raises(ValueError, match="1 to 3"):
        await delegator.run(["valid", "   "], profile="work")

    await delegator.run(["Long job"], profile="work", background=True)
    await asyncio.wait_for(started.wait(), timeout=2.0)
    assert len(delegator._tasks) == 1

    stopped = await delegator.stop_all()
    assert stopped == 1
    assert delegator._tasks == {}
    [run] = store.children("parent:stop")
    assert run.state == "stopped"


@pytest.mark.asyncio
async def test_delegate_task_tool_spec_and_handler(tmp_path: Path):
    calls: list[tuple[list[str], str, bool]] = []

    async def fake_delegate(tasks: list[str], *, profile: str = "work", background: bool = False) -> str:
        calls.append((tasks, profile, background))
        return f"ran {len(tasks)} as {profile} (bg={background})"

    box_disabled = Toolbox()
    assert "delegate_task" not in box_disabled.verbs()
    assert "delegate_task" not in box_disabled.verbs(toolset="voice")

    class _DelegateService:
        async def run(
            self,
            tasks: list[str],
            *,
            profile: str = "work",
            background: bool = False,
        ) -> str:
            return await fake_delegate(tasks, profile=profile, background=background)

    box = Toolbox()
    await boot_plugin_features(
        box, tmp_path, ("delegate",), {"delegate": _DelegateService()}
    )
    assert "delegate_task" in box.verbs(toolset="voice")
    assert "delegate_task" not in box.verbs(toolset="work")
    assert "delegate_task" not in box.verbs(toolset="research")
    assert "delegate_task" not in box.verbs(toolset="minimal")

    schema, handler = box.verbs(toolset="voice")["delegate_task"]
    assert schema["function"]["name"] == "delegate_task"
    assert set(schema["function"]["parameters"]["properties"]["profile"]["enum"]) == {
        "work",
        "research",
    }

    res1 = await handler({"tasks": ["Fix tests"], "profile": "work", "background": False})
    assert res1 == "ran 1 as work (bg=False)"

    res2 = await handler({"task": "Read docs", "profile": "research", "background": True})
    assert res2 == "ran 1 as research (bg=True)"

    bad = await handler({"tasks": []})
    assert bad.startswith("Failed:")
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_brain_wires_delegator_toolbox_and_stop_runs(tmp_path: Path, monkeypatch):
    from heare.brain import Brain

    settings = Settings(
        path=tmp_path / "config.toml",
        identity_file=tmp_path / "settings" / "identity.json",
        db_path=tmp_path / "heare.db",
        memory_dir=tmp_path / "memory",
        events_dir=tmp_path / "events",
        intents_path=tmp_path / "reminders.json",
        parts_dir=tmp_path / "parts",
        deepseek_api_key="test-key",
    )
    brain = Brain(settings)
    try:
        plugin_host, plugin_kernel = await boot_plugin_features(
            brain._toolbox,
            tmp_path,
            ("delegate",),
            {"delegate": brain._plugin_delegate},
        )
        try:
            assert "delegate_task" in brain._toolbox.verbs(toolset="voice")

            gate = asyncio.Event()

            async def slow_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
                gate.set()
                await asyncio.sleep(60)
                yield {"type": "delta", "text": "never"}

            monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", slow_stream)

            msg = await brain._delegator.run(
                ["Long delegated task"], profile="research", background=True
            )
            assert msg.startswith("Started background research task")
            await asyncio.wait_for(gate.wait(), timeout=2.0)

            stopped = await brain.core.stop_runs()
            assert stopped == 1
            assert brain._delegator._tasks == {}
        finally:
            plugin_host.close()
            await plugin_kernel.stop()
    finally:
        brain.memory.close()


@pytest.mark.asyncio
async def test_delegator_clears_pre_tool_narration_and_keeps_fallback(
    tmp_path: Path, monkeypatch
):
    turn = {"n": 0, "empty_after": False}

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        turn["n"] += 1
        if turn["n"] in (1, 3):
            yield {"type": "delta", "text": "I'll read the file."}
            yield {
                "type": "tool_call",
                "id": f"call_{turn['n']}",
                "name": "mcp__native_hands__read_file",
                "arguments": '{"path": "calc.py"}',
            }
        elif not turn["empty_after"]:
            yield {"type": "delta", "text": "Прочитано файл calc.py."}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    store = RunStore(tmp_path / "runs.db")
    box = Toolbox(bodies=lambda: _Bodies())
    delegator = Delegator(
        _settings(tmp_path),
        box,
        store=lambda: store,
        parent_run_id=lambda: "parent:clean",
    )

    out = await delegator.run(["Inspect calc.py"], profile="research")
    assert out == "Прочитано файл calc.py."

    turn["empty_after"] = True
    fallback = await delegator.run(["Inspect calc.py again"], profile="research")
    assert fallback == "I'll read the file."

    runs = store.children("parent:clean")
    assert [r.result for r in runs] == [
        {"summary": "Прочитано файл calc.py."},
        {"summary": "I'll read the file."},
    ]


@pytest.mark.asyncio
async def test_concurrent_delegation_does_not_mutate_shared_toolbox(tmp_path: Path, monkeypatch):
    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        await asyncio.sleep(0.01)
        yield {"type": "delta", "text": "ok"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    box = Toolbox(bodies=lambda: _Bodies())
    assert box._body_effects == {}
    assert box._body_tiers == {}

    delegator = Delegator(_settings(tmp_path), box)
    out = await delegator.run(["Task A", "Task B"], profile="research")
    assert "Task A" in out and "Task B" in out
    assert box._body_effects == {}
    assert box._body_tiers == {}
