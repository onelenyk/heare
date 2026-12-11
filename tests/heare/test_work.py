"""The WorkLoop: a separate orchestrator that plans, delegates and synthesises."""

from __future__ import annotations

import pytest

from heare.reactive.agent.contracts import Budget, TaskBrief
from heare.reactive.agent.run_store import RunStore
from heare.reactive.agent.work import WorkLoop, WorkTools


class _Box:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def verbs(self):
        async def read(args: dict) -> str:
            self.calls.append("read")
            return "alpha_marker is in alpha.py"

        async def spawn(args: dict) -> str:
            self.calls.append("spawn")
            return "child"

        schema = {"type": "function", "function": {"name": "none", "parameters": {}}}
        out = {
            "read_file": (schema, read),
            "plans": (schema, read),
            "subagent": (schema, spawn),
            "scouts": (schema, spawn),
            "reviewers": (schema, spawn),
            "worker": (schema, spawn),
            "workers": (schema, spawn),
        }
        return out

    def read_only(self, name: str) -> bool:
        return name in {"read_file", "plans"}

    def acknowledging(self) -> set[str]:
        return set()

    def lookup(self, name: str) -> bool:
        return True


class _Settings:
    deepseek_api_key = "test"
    llm_provider = "deepseek"


def test_work_tools_offer_plan_spawning_and_research():
    tools = WorkTools(_Box(), spawn={
        name: (lambda args, _name=name: _name)
        for name in ("subagent", "scouts", "reviewers", "worker", "workers",
                     "plan", "step")
    })
    verbs = tools.verbs()

    assert {"plan", "step", "subagent", "scouts", "worker", "read_file"} <= set(verbs)
    assert "merge" not in verbs
    assert tools.read_only("read_file") is True
    assert tools.read_only("worker") is False
    assert tools.gate_required("worker") is False


@pytest.mark.asyncio
async def test_the_orchestrator_plans_delegates_and_returns_one_answer(monkeypatch, tmp_path):
    calls = 0

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal calls
        system = str(messages[0].get("content") or "")
        if "read-only scout" in system:
            yield {"type": "delta", "text": "found alpha_marker"}
            return
        calls += 1
        if calls == 1:
            yield {"type": "tool_call", "id": "c1", "name": "plan",
                   "arguments": '{"steps": ["find the marker"]}'}
        elif calls == 2:
            yield {"type": "tool_call", "id": "c2", "name": "step",
                   "arguments": '{"text": "looking"}'}
        elif calls == 3:
            yield {"type": "tool_call", "id": "c3", "name": "subagent",
                   "arguments": '{"brief": "find the marker", "role": "scout"}'}
        else:
            yield {"type": "delta", "text": "synthesis: found alpha_marker"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    store = RunStore(tmp_path / "runs.sqlite")
    loop = WorkLoop(
        _Settings(), _Box(),
        TaskBrief(role="orchestrator", goal="find the marker", budget=Budget(steps=8)),
        store=store, run_id="work-1", parent_run_id="chat",
    )

    result = await loop.run()

    assert result.status == "done"
    assert result.summary == "synthesis: found alpha_marker"
    root = store.get("work-1")
    assert root is not None and root.role == "orchestrator" and root.depth == 0
    assert root.state == "done"
    assert root.step == "looking"
    assert [item["content"] for item in root.plan] == ["find the marker"]
    children = store.children("work-1")
    assert len(children) == 1 and children[0].role == "scout" and children[0].depth == 1


@pytest.mark.asyncio
async def test_the_work_tool_starts_the_loop_and_hands_back_the_id():
    from types import SimpleNamespace

    from heare.reactive.tools.work import _work

    seen: list[tuple[str, str, bool, int]] = []

    async def start(brief: str, repo: str, background: bool, steps: int) -> str:
        seen.append((brief, repo, background, steps))
        return "Started work-1."

    ctx = SimpleNamespace(work=start, wait_work=None, stop_work=None)
    answer = await _work({"brief": "find it", "repo": "/repo",
                          "background": True, "steps": 2}, ctx)
    assert answer == "Started work-1."
    assert seen == [("find it", "/repo", True, 4)]


@pytest.mark.asyncio
async def test_steering_reaches_the_orchestrator_before_its_next_step(monkeypatch):
    from heare.reactive.agent.loop import AgentLoop

    seen: list[list[dict]] = []

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        seen.append([dict(message) for message in messages])
        if len(seen) == 1:
            yield {"type": "tool_call", "id": "c1", "name": "read_file",
                   "arguments": "{}"}
        else:
            yield {"type": "delta", "text": "done"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    steers = ["focus on beta.py"]

    async def next_steer():
        return steers.pop(0) if steers else None

    box = _Box()
    loop = AgentLoop(_Settings(), tools=box, steer=next_steer)
    events = [event async for event in loop.run(
        [{"role": "user", "content": "go"}], [box.verbs()["read_file"][0]],
        thread_id="t", session_id="s", session_epoch=0,
        handoff_summary="", pinned_invariants=[],
    )]

    assert any("focus on beta.py" in str(message.get("content") or "")
               for message in seen[1])
    assert any(event.get("type") == "steered" for event in events)
