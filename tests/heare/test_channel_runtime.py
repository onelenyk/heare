"""The executable channel runtime: declarations, callbacks, registry and API."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer

from heare.api.registry import Registry
from heare.api.server import Screen, build
from heare.config import Settings
from heare.features import Features
from heare.plugin_host import PluginHost
from heare.kernel import Kernel
from heare.kernel.adapters import AllowAll, MemoryBackend
from tests.heare.fakes import open_room

RADIO = '''
async def setup(k):
    store = k.store("events")

    async def received(call, data):
        await store.put("received", dict(data))

    async def said(call, data):
        await store.put("say", dict(data))

    async def controlled(call, data):
        await store.put("control", dict(data))

    k.channel(
        "radio",
        forms=["input", "output"],
        about="A radio channel",
        controls=[
            {"name": "volume", "kind": "slider", "value": 1.0},
            {"name": "mute", "kind": "toggle", "value": False},
        ],
    )
    k.on("received.radio", received)
    k.on("say.radio", said)
    k.on("control.radio", controlled)
'''

PROBE = '''
async def setup(k):
    channels = k.service("channels")

    async def ping(call, args):
        await channels.channel("radio").say("pong")
        return "sent"

    k.skill(
        "ping",
        about="Say pong on the radio",
        params={"type": "object", "properties": {}},
        effect="local",
        run=ping,
    )
'''


class FixedClock:
    def now(self) -> float:
        return 1_760_000_000.0

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)


def write_feature(root: Path, name: str, source: str,
                  *, needs: tuple[str, ...] = ()) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    manifest = (
        f"id = {json.dumps(name)}\n"
        "about = \"test plugin\"\n"
        f"needs = {json.dumps(list(needs))}\n"
    )
    (folder / "plugin.toml").write_text(manifest, encoding="utf-8")
    (folder / "plugin.py").write_text(source, encoding="utf-8")


async def settle(turns: int = 40) -> None:
    for _ in range(turns):
        await asyncio.sleep(0)


async def test_declared_channel_exposes_say_control_state_and_callbacks(tmp_path):
    write_feature(tmp_path, "radio", RADIO, needs=("store", "events"))
    write_feature(tmp_path, "probe", PROBE, needs=("events", "channels"))
    kernel = Kernel(
        clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll()
    )
    try:
        await kernel.boot(plugins_dir=tmp_path)
        await settle()

        runtime = kernel.channels
        assert runtime.names() == ["radio"]
        assert "channels" in kernel.services
        channel = runtime.channel("radio")
        assert channel.name == "radio"
        assert channel.feature == "radio"
        assert channel.forms == ["input", "output"]
        assert channel.about == "A radio channel"
        assert channel.state()["values"] == {"volume": 1.0, "mute": False}

        sent = await runtime.say("radio", "hello")
        assert sent == 1
        await settle()
        assert await store_value(kernel, "radio/events", "say") == {
            "text": "hello", "channel": "radio",
        }

        state = await channel.control("volume", 0.25)
        assert state["values"]["volume"] == 0.25
        assert next(c for c in state["controls"]
                    if c["name"] == "volume")["value"] == 0.25
        await settle()
        assert await store_value(kernel, "radio/events", "control") == {
            "channel": "radio", "name": "volume", "value": 0.25,
        }

        received = await channel.received("over", addressed=True, speech_ms=50.0)
        assert received == 1
        await settle()
        assert await store_value(kernel, "radio/events", "received") == {
            "text": "over", "channel": "radio",
            "addressed": True, "speech_ms": 50.0,
        }

        # A feature that declared the "channels" need can use the same service.
        result = await kernel.call("probe.ping", {})
        assert result.value == "sent"
        await settle()
        assert await store_value(kernel, "radio/events", "say") == {
            "text": "pong", "channel": "radio",
        }
    finally:
        await kernel.stop()


async def store_value(kernel: Kernel, key: str, field: str) -> Any:
    data = kernel.backend.load(key)
    return data.get(field)


async def test_channel_runtime_validates_forms_and_controls(tmp_path):
    write_feature(tmp_path, "radio", RADIO, needs=("store", "events"))
    kernel = Kernel(
        clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll()
    )
    try:
        await kernel.boot(plugins_dir=tmp_path)
        with pytest.raises(KeyError):
            kernel.channels.channel("missing")
        with pytest.raises(KeyError):
            await kernel.channels.control("radio", "warp", 1)
    finally:
        await kernel.stop()


async def test_registry_channel_view_is_executable_without_runtime():
    events: list[dict[str, Any]] = []

    def emit(kind: str, **data: Any) -> None:
        events.append({"kind": kind, **data})

    registry = Registry(Path("/nonexistent/parts.json"), emit)
    registry.declare_channel({
        "feature": "radio",
        "name": "radio",
        "forms": ["input", "output"],
        "about": "A radio channel",
        "controls": [{"name": "volume", "value": 1.0}],
    })

    metadata = registry.channels()
    assert metadata == [{
        "feature": "radio",
        "name": "radio",
        "forms": ["input", "output"],
        "about": "A radio channel",
        "controls": [{"name": "volume", "value": 1.0}],
    }]
    events.clear()
    view = registry.channel("radio")
    assert view.state() == {
        "feature": "radio",
        "name": "radio",
        "forms": ["input", "output"],
        "about": "A radio channel",
        "controls": [{"name": "volume", "value": 1.0}],
        "values": {"volume": 1.0},
    }

    state = await view.control("volume", 0.5)
    assert state["values"] == {"volume": 0.5}
    await view.say("hello")
    await view.received("over", addressed=True)

    assert [event["kind"] for event in events] == ["control", "say", "received"]
    assert events[0] == {"kind": "control", "channel": "radio",
                         "name": "volume", "value": 0.5}
    assert events[1] == {"kind": "say", "channel": "radio", "text": "hello"}
    assert events[2] == {
        "kind": "received", "channel": "radio", "text": "over",
        "addressed": True,
    }
    assert metadata == registry.channels()
    assert registry.state("radio")["values"] == {"volume": 0.5}
    with pytest.raises(KeyError):
        await view.control("missing", 1)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        path=tmp_path / "config.toml",
        api_token_file=tmp_path / "token",
        screens_dir=tmp_path / "screens",
        parts_file=tmp_path / "parts.json",
        parts_dir=tmp_path / "parts",
        part_tokens_file=tmp_path / "part_tokens.json",
        pair_codes_file=tmp_path / "pair_codes.json",
        memory_dir=tmp_path / "memory",
        heard_dir=tmp_path / "heard",
        machine_name_file=tmp_path / "machine_name",
        backups_dir=tmp_path / "home" / "backups",
    )


async def test_api_routes_channel_events_and_keeps_state_metadata(tmp_path):
    write_feature(tmp_path, "radio", RADIO, needs=("store", "events"))
    room = await open_room()
    room.core.add_output(Screen(room.core))
    kernel = Kernel(
        clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll()
    )
    host = PluginHost(kernel, Features(room.core.state.emit))
    client = TestClient(TestServer(build(
        room.core, _settings(tmp_path),
        features=Features(room.core.state.emit),
        plugin_host=host,
    )))
    try:
        await client.start_server()
        await host.boot(plugins_dir=tmp_path)
        await settle()
        auth = {"X-Heare-Token": (tmp_path / "token").read_text()}
        events = room.core.state.subscribe()

        state = await (await client.get("/api/state", headers=auth)).json()
        assert state["channels"] == [{
            "feature": "radio",
            "name": "radio",
            "forms": ["input", "output"],
            "about": "A radio channel",
            "controls": [
                {"name": "volume", "kind": "slider", "value": 1.0},
                {"name": "mute", "kind": "toggle", "value": False},
            ],
        }]

        heard = await client.post("/api/input", json={
            "kind": "heard", "channel": "radio", "text": "over",
            "addressed": True,
        }, headers=auth)
        assert heard.status == 200
        await settle()
        assert await store_value(kernel, "radio/events", "received") == {
            "text": "over", "channel": "radio", "addressed": True,
        }

        turned = await client.post("/api/controls", json={
            "part": "radio", "name": "volume", "value": 0.5,
        }, headers=auth)
        assert turned.status == 200
        body = await turned.json()
        assert body["values"] == {"volume": 0.5, "mute": False}
        await settle()
        assert await store_value(kernel, "radio/events", "control") == {
            "channel": "radio", "name": "volume", "value": 0.5,
        }

        await kernel.channels.channel("radio").say("hello")
        await settle()
        assert await store_value(kernel, "radio/events", "say") == {
            "text": "hello", "channel": "radio",
        }

        seen: list[str] = []
        while not events.empty():
            seen.append(events.get_nowait().kind)
        assert "received" in seen and "control" in seen and "say" in seen

        after = await (await client.get("/api/state", headers=auth)).json()
        radio = next(entry for entry in after["channels"]
                     if entry["name"] == "radio")
        assert radio["forms"] == ["input", "output"]
        assert radio["about"] == "A radio channel"
        assert radio["controls"] == [
            {"name": "volume", "kind": "slider", "value": 1.0},
            {"name": "mute", "kind": "toggle", "value": False},
        ]
        assert kernel.channels.channel("radio").state()["values"] == {
            "volume": 0.5, "mute": False,
        }
    finally:
        await client.close()
        host.close()
        await kernel.stop()
        await room.close()
