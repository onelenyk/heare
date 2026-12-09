"""The bounded read-only scout: same loop, no writes, one compressed answer."""

from __future__ import annotations

import asyncio

import pytest

from heare.reactive.agent.run_store import RunStore
from heare.reactive.agent.subagent import ReadOnlyTools, run_children, run_read_only


class _Box:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def verbs(self):
        async def run(args: dict) -> str:
            self.calls.append(str(args.get("name") or ""))
            return "ok"

        return {
            "read_file": ({"type": "function", "function": {"name": "read_file"}}, run),
            "write_file": ({"type": "function", "function": {"name": "write_file"}}, run),
        }

    def read_only(self, name: str) -> bool:
        return name == "read_file"

    def acknowledging(self) -> set[str]:
        return set()


def test_the_child_sees_only_read_tools():
    box = _Box()
    child = ReadOnlyTools(box)

    assert set(child.verbs()) == {"read_file"}
    assert child.read_only("read_file") is True
    assert child.read_only("write_file") is False
    assert child.acknowledging() == set()

    assert "may not read secrets" in asyncio.run(
        child.verbs()["read_file"][1]({"path": "~/.ssh/id_rsa"}))


@pytest.mark.asyncio
async def test_the_child_returns_only_its_answer(monkeypatch):
    class _Settings:
        deepseek_api_key = "test"
        llm_provider = "deepseek"

    seen_tools: list[list[str]] = []

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        seen_tools.append([((t.get("function") or {}).get("name") or "") for t in (tools or [])])
        yield {"type": "delta", "text": "found: calc.py has add()"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    answer = await run_read_only(_Settings(), _Box(), "find add", role="scout")

    assert answer == "found: calc.py has add()"
    assert "write_file" not in seen_tools[0]
    assert "read_file" in seen_tools[0]


@pytest.mark.asyncio
async def test_two_scouts_run_in_parallel_and_share_a_parent(tmp_path):
    class _Settings:
        deepseek_api_key = "test"
        llm_provider = "deepseek"

    entered = 0
    release = asyncio.Event()

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal entered
        entered += 1
        mine = entered
        if entered == 2:
            release.set()
        await asyncio.wait_for(release.wait(), 1.0)
        yield {"type": "delta", "text": f"answer {mine}"}

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    store = RunStore(tmp_path / "runs.sqlite")
    try:
        results = await run_children(
            _Settings(), _Box(), ["one", "two"], parent_run_id="root", store=store)
    finally:
        monkeypatch.undo()

    assert [result.summary for result in results] == ["answer 1", "answer 2"]
    children = store.children("root")
    assert len(children) == 2
    assert all(child.state == "done" for child in children)
