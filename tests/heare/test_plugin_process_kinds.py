"""Tests for the channel and skills plugin declaration kinds."""

from __future__ import annotations

import asyncio

import pytest

from heare.features import Features
from heare.kernel import CallContext, Kernel, Ok
from heare.kernel.adapters import AllowAll, MemoryBackend
from heare.plugin_host import PluginHost
from tests.heare.plugin_support import write_plugin


CHANNEL = '''
async def setup(plugin):
    plugin.channel(
        "radio",
        forms=["input", "output"],
        about="A radio channel",
        controls=[{"name": "volume"}],
    )
'''

CHANNEL_DEFAULTS = '''
async def setup(plugin):
    plugin.channel("notes-in", forms=["input"])
'''

SKILL = '''
async def _run(call, args):
    return f"ran {args.get('word')}"

async def setup(plugin):
    plugin.skill(
        "lookup_word",
        about="Look up one word",
        params={"type": "object", "properties": {
            "word": {"type": "string"},
        }},
        run=_run,
        effect="change",
        within=5,
        tier="write",
        toolsets=["research"],
        acknowledging=True,
    )
'''

SKILL_DEFAULTS = '''
async def _run(call, args):
    return "ok"

async def setup(plugin):
    plugin.skill(
        "ping_me",
        about="Ping",
        params={"type": "object", "properties": {}},
        run=_run,
    )
'''


async def settle(turns: int = 80) -> None:
    for _ in range(turns):
        await asyncio.sleep(0)


class FixedClock:
    def __init__(self, now: float = 1_760_000_000.0) -> None:
        self._now = float(now)

    def now(self) -> float:
        return self._now

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)


def make_kernel() -> Kernel:
    return Kernel(clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll())


async def test_channel_declaration_publishes_and_host_collects(tmp_path):
    write_plugin(tmp_path, "station", CHANNEL)
    kernel = make_kernel()
    events: list[dict] = []
    kernel.on("channel.declared", lambda ctx, data: events.append(data))
    features = Features(lambda kind, **data: None)
    host = PluginHost(kernel, features)
    try:
        await host.boot(plugins_dir=tmp_path)
        await settle()
        assert events == [{
            "feature": "station",
            "name": "radio",
            "forms": ["input", "output"],
            "about": "A radio channel",
            "controls": [{"name": "volume"}],
        }]
        assert host.channels() == events
    finally:
        host.close()
        await kernel.stop()


async def test_channel_optional_fields_default(tmp_path):
    write_plugin(tmp_path, "notes", CHANNEL_DEFAULTS)
    kernel = make_kernel()
    events: list[dict] = []
    kernel.on("channel.declared", lambda ctx, data: events.append(data))
    try:
        await kernel.boot(plugins_dir=tmp_path)
        await settle()
        assert events == [{
            "feature": "notes",
            "name": "notes-in",
            "forms": ["input"],
            "about": "",
            "controls": [],
        }]
    finally:
        await kernel.stop()


async def test_skill_declaration_publishes_tool_and_exposes_capability(tmp_path):
    write_plugin(tmp_path, "words", SKILL)
    kernel = make_kernel()
    skills: list[dict] = []
    kernel.on("model.skill", lambda ctx, data: skills.append(data))
    try:
        await kernel.boot(plugins_dir=tmp_path)
        await settle()
        assert skills == [{
            "name": "words.lookup_word",
            "description": "Look up one word",
            "parameters": {"type": "object", "properties": {
                "word": {"type": "string"}}},
            "effect": "change",
            "tier": "write",
            "toolsets": ["research"],
            "model": "mcp__words__lookup_word",
            "acknowledging": True,
        }]
        assert "words.lookup_word" in kernel.capability_names()
        result = await kernel.call(
            "words.lookup_word", {"word": "hello"},
            ctx=CallContext(trace="t1"),
        )
        assert result == Ok("ran hello")
    finally:
        await kernel.stop()


async def test_skill_optional_fields_default(tmp_path):
    write_plugin(tmp_path, "words", SKILL_DEFAULTS)
    kernel = make_kernel()
    skills: list[dict] = []
    kernel.on("model.skill", lambda ctx, data: skills.append(data))
    try:
        await kernel.boot(plugins_dir=tmp_path)
        await settle()
        assert skills[0]["name"] == "words.ping_me"
        assert skills[0]["model"] == "mcp__words__ping_me"
        assert skills[0]["effect"] == "local"
        assert skills[0]["tier"] is None
        assert skills[0]["toolsets"] == []
        assert skills[0]["acknowledging"] is False
    finally:
        await kernel.stop()


CHANNEL_BAD = [
    "plugin.channel('Bad', forms=['input'])",
    "plugin.channel('radio', forms=[])",
    "plugin.channel('radio', forms=['sideways'])",
    "plugin.channel('radio', forms='input')",
    "plugin.channel('radio', forms=['input'], about=3)",
    "plugin.channel('radio', forms=['input'], controls=['x'])",
]


@pytest.mark.parametrize("body", CHANNEL_BAD)
async def test_invalid_channel_fails_at_boot(tmp_path, body):
    write_plugin(tmp_path, "radio", f"async def setup(plugin):\n    {body}\n")
    kernel = make_kernel()
    try:
        with pytest.raises(ValueError):
            await kernel.boot(plugins_dir=tmp_path)
    finally:
        await kernel.stop()


SKILL_BAD = [
    "plugin.skill('Bad-Name', about='x', params={'type': 'object'}, run=lambda c, a: 'x')",
    "plugin.skill('ping', about='   ', params={'type': 'object'}, run=lambda c, a: 'x')",
    "plugin.skill('ping', about='x', params='object', run=lambda c, a: 'x')",
    "plugin.skill('ping', about='x', params={'type': 'string'}, run=lambda c, a: 'x')",
    "plugin.skill('ping', about='x', params={'type': 'object'}, run=3)",
    "plugin.skill('ping', about='x', params={'type': 'object'}, run=lambda c, a: 'x', effect='other')",
    "plugin.skill('ping', about='x', params={'type': 'object'}, run=lambda c, a: 'x', within=0)",
    "plugin.skill('ping', about='x', params={'type': 'object'}, run=lambda c, a: 'x', tier='super')",
    "plugin.skill('ping', about='x', params={'type': 'object'}, run=lambda c, a: 'x', toolsets=[3])",
]


@pytest.mark.parametrize("body", SKILL_BAD)
async def test_invalid_skill_fails_at_boot(tmp_path, body):
    write_plugin(tmp_path, "words", f"async def setup(plugin):\n    {body}\n")
    kernel = make_kernel()
    try:
        with pytest.raises(ValueError):
            await kernel.boot(plugins_dir=tmp_path)
    finally:
        await kernel.stop()
