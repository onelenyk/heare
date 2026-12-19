"""Plugin channel declarations reach the active door's registry and state."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from aiohttp.test_utils import TestClient, TestServer

from heare.api.registry import Registry
from heare.api.server import Screen, build
from heare.config import Settings
from heare.features import Features
from heare.plugin_host import PluginHost
from heare.plugins import Kernel
from tests.heare.fakes import open_room

FEATURES = (
    Path(__file__).resolve().parents[2]
    / "packages"
    / "heare"
    / "heare"
    / "features"
)


def _copy_channels(tmp_path: Path) -> Path:
    root = tmp_path / "plugin-features"
    root.mkdir()
    for name in ("voice", "telegram"):
        shutil.copytree(
            FEATURES / name,
            root / name,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
    return root


async def test_plugin_channels_are_declared_into_the_registry(tmp_path):
    root = _copy_channels(tmp_path)
    events: list[dict[str, Any]] = []

    def emit(kind: str, **data: Any) -> None:
        events.append({"kind": kind, **data})

    registry = Registry(tmp_path / "parts.json", emit)
    kernel = Kernel()
    host = PluginHost(kernel, Features(lambda *a, **kw: None))
    host.add_channel_listener(registry.declare_channel)
    try:
        await host.boot(features_dir=root)

        channels = registry.channels()
        assert [entry["name"] for entry in channels] == ["telegram", "voice"]
        by_name = {entry["name"]: entry for entry in channels}
        for name in ("telegram", "voice"):
            entry = by_name[name]
            assert entry["feature"] == name
            assert entry["name"] == name
            assert entry["forms"] == ["input", "output"]
            assert isinstance(entry["about"], str) and entry["about"]
            assert isinstance(entry["controls"], list)
        voice_controls = [c["name"] for c in by_name["voice"]["controls"]]
        assert "mic" in voice_controls and "speaker" in voice_controls
        assert by_name["telegram"]["controls"] == []

        declared = [event for event in events if event["kind"] == "channel"]
        assert sorted(event["channel"] for event in declared) == [
            "telegram",
            "voice",
        ]
        for event in declared:
            assert event["forms"] == ["input", "output"]

        # The host still reports its collected declarations.
        assert sorted(entry["name"] for entry in host.channels()) == [
            "telegram",
            "voice",
        ]
    finally:
        host.close()
        await kernel.stop()


async def test_api_state_lists_plugin_channels(tmp_path):
    room = await open_room()
    settings = Settings(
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
    room.core.add_output(Screen(room.core))
    kernel = Kernel()
    host = PluginHost(kernel, Features(room.core.state.emit))
    client = TestClient(
        TestServer(
            build(
                room.core,
                settings,
                features=Features(room.core.state.emit),
                plugin_host=host,
            )
        )
    )
    try:
        await client.start_server()
        await host.boot(features_dir=_copy_channels(tmp_path))
        auth = {"X-Heare-Token": (tmp_path / "token").read_text()}
        response = await client.get("/api/state", headers=auth)
        assert response.status == 200
        state = await response.json()
        by_name = {entry["name"]: entry for entry in state["channels"]}
        assert [entry["name"] for entry in state["channels"]] == [
            "telegram",
            "voice",
        ]
        for name in ("telegram", "voice"):
            assert by_name[name]["forms"] == ["input", "output"]
    finally:
        await client.close()
        host.close()
        await kernel.stop()
        await room.close()
