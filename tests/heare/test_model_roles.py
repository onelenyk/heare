"""Per-role models: an allowlist, a fallback, and a per-run cost cap."""

from __future__ import annotations

import pytest

from heare.reactive.agent.llm import resolve_llm, role_llm
from heare.reactive.agent.loop import AgentLoop


class _Settings:
    llm_provider = "deepseek"
    deepseek_api_key = "test"
    deepseek_model = "deepseek-v4-flash"
    groq_api_key = ""
    analyst_provider = "deepseek"
    analyst_model = "deepseek-v4-pro"


def test_a_role_model_is_used_when_the_provider_allows_it():
    assert resolve_llm(_Settings(), model="deepseek-v4-pro").model == "deepseek-v4-pro"


def test_an_unknown_model_falls_back_to_the_configured_one():
    assert resolve_llm(_Settings(), model="not-a-model").model == "deepseek-v4-flash"


def test_a_role_provider_without_a_key_falls_back_to_the_main_one():
    cfg = resolve_llm(_Settings(), provider="groq", model="llama")
    assert cfg.provider == "deepseek"
    assert cfg.model == "deepseek-v4-flash"


def test_role_llm_reads_the_role_keys():
    assert role_llm(_Settings(), "analyst") == ("deepseek", "deepseek-v4-pro")
    assert role_llm(_Settings(), "work") == (None, None)


class _Tools:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def verbs(self):
        async def peek(args: dict) -> str:
            self.calls.append("peek")
            return "seen"

        return {"peek": (
            {"type": "function", "function": {"name": "peek", "parameters": {}}}, peek)}

    def acknowledging(self) -> set[str]:
        return set()

    def read_only(self, name: str) -> bool:
        return False

    def lookup(self, name: str) -> bool:
        return True


@pytest.mark.asyncio
async def test_a_run_stops_at_its_cost_cap(monkeypatch):
    calls = 0

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal calls
        calls += 1
        yield {"type": "tool_call", "id": "c1", "name": "peek", "arguments": "{}"}
        yield {"type": "usage", "input_tokens": 10, "output_tokens": 10,
               "cost_usd": 2.0}
        yield {"type": "delta", "text": "working"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    tools = _Tools()
    loop = AgentLoop(_Settings(), tools=tools, max_cost=1.0)
    schema = tools.verbs()["peek"][0]

    events = [event async for event in loop.run(
        [{"role": "user", "content": "look"}], [schema],
        thread_id="t", session_id="s", session_epoch=0,
        handoff_summary="", pinned_invariants=[],
    )]

    assert tools.calls == ["peek"]
    assert calls == 1  # the cap stops the second model pass
    assert any("cost cap" in str(event.get("text") or "")
               for event in events if event.get("type") == "delta")


@pytest.mark.asyncio
async def test_the_cost_cap_uses_the_price_table_when_the_provider_is_silent(monkeypatch):
    calls = 0

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal calls
        calls += 1
        yield {"type": "tool_call", "id": "c1", "name": "peek", "arguments": "{}"}
        yield {"type": "usage", "input_tokens": 1_000_000,
               "output_tokens": 1_000_000, "cost_usd": None}
        yield {"type": "delta", "text": "working"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    tools = _Tools()
    loop = AgentLoop(_Settings(), tools=tools, max_cost=0.1)
    events = [event async for event in loop.run(
        [{"role": "user", "content": "look"}], [tools.verbs()["peek"][0]],
        thread_id="t", session_id="s", session_epoch=0,
        handoff_summary="", pinned_invariants=[],
    )]

    assert calls == 1
    assert any("cost cap" in str(event.get("text") or "")
               for event in events if event.get("type") == "delta")
