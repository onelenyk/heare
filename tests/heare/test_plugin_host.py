"""Tests for the bridge from plugin panels to the existing Features registry."""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from heare.config import Settings
from heare.features import Feature, Features
from heare.plugin_host import PluginHost
from heare.plugins import Kernel
from heare.plugins.adapters import AllowAll, MemoryBackend
from heare.reactive.tools.toolbox import Toolbox
from tests.heare.plugin_support import ChatStub

NOTES = '''
async def setup(k):
    store = k.store("notes")
    await store.put("a", {"key": "a", "text": "alpha"})
    await store.put("b", {"key": "b", "text": "beta"})

    async def read_panel():
        rows = sorted((await store.all()).values(), key=lambda row: row["key"])
        return {"state": "ready", "items": rows}

    async def act(name, value):
        if name == "delete":
            await store.remove(str(value))
            return {"ok": True}
        raise ValueError(f"unknown action: {name}")

    return {"panel": {"title": "Notes", "group": "work",
                      "read": read_panel, "act": act}}
'''

PINS = '''
async def setup(k):
    store = k.store()

    async def read_panel():
        return {"state": "ready", "count": len(await store.all())}

    async def act(name, value):
        raise ValueError(f"unknown action: {name}")

    return {"panel": {"title": "Pins",
                      "read": read_panel, "act": act}}
'''

SCALAR = '''
async def setup(k):
    async def read_panel():
        return 3

    async def act(name, value):
        return None

    return {"panel": {"title": "Scalar", "group": "work",
                      "read": read_panel, "act": act}}
'''

LATE = '''
async def setup(k):
    async def read_panel():
        return {"state": "ready", "value": "v1"}

    async def act(name, value):
        return None

    async def hi(call, args):
        return "hi v1"

    return {
        "panel": {"title": "Late", "read": read_panel, "act": act},
        "tools": [{
            "name": "hi",
            "about": "Say hi",
            "params": {"type": "object", "properties": {}},
            "effect": "local",
            "run": hi,
        }],
    }
'''


def _rewrite_feature(root: Path, name: str, source: str) -> None:
    folder = root / name
    header = f"NAME = {name!r}\nABOUT = 'test feature'\nNEEDS = ()\n\n"
    (folder / "feature.py").write_text(header + source, encoding="utf-8")


class FixedClock:
    def __init__(self, now: float = 1_760_000_000.0) -> None:
        self._now = float(now)

    def now(self) -> float:
        return self._now

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)


def write_feature(root: Path, name: str, *, needs: tuple[str, ...] = (),
                  source: str, about: str = "test feature") -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    header = f"NAME = {name!r}\nABOUT = {about!r}\nNEEDS = {needs!r}\n\n"
    (folder / "feature.py").write_text(header + source, encoding="utf-8")
    return folder


def _features() -> tuple[Features, list[dict[str, object]]]:
    events: list[dict[str, object]] = []

    def emit(kind: str, **data: object) -> None:
        events.append({"kind": kind, **data})

    return Features(emit), events


@asynccontextmanager
async def running(
    tmp_path: Path,
) -> AsyncIterator[tuple[Kernel, Features, list[dict[str, object]], PluginHost]]:
    kernel = Kernel(
        clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll()
    )
    features, events = _features()
    host = PluginHost(kernel, features)
    try:
        await host.boot(features_dir=tmp_path)
        yield kernel, features, events, host
    finally:
        host.close()
        await kernel.stop()


async def test_a_panel_appears_in_features_and_reads_its_store(tmp_path):
    write_feature(tmp_path, "notes", needs=("store",), source=NOTES)
    async with running(tmp_path) as (kernel, features, _events, _host):
        listed = await asyncio.to_thread(features.list)
        [item] = listed["features"]
        assert item["id"] == "notes"
        assert item["title"] == "Notes"
        assert item["about"] == "test feature"
        assert item["group"] == "work"
        assert item["order"] == 50
        assert item["state"] == "ready"
        assert item["items"] == [
            {"key": "a", "text": "alpha"},
            {"key": "b", "text": "beta"},
        ]
        # The synchronous read runs in a worker thread, like the HTTP route.
        feature = features._features["notes"]
        assert await asyncio.to_thread(feature.read) == {
            "state": "ready",
            "items": [
                {"key": "a", "text": "alpha"},
                {"key": "b", "text": "beta"},
            ],
        }


async def test_an_action_calls_the_plugin_and_read_reflects_it(tmp_path):
    write_feature(tmp_path, "notes", needs=("store",), source=NOTES)
    async with running(tmp_path) as (kernel, features, events, _host):
        answer = await features.act("notes", "delete", "a")
        assert answer["ok"] is True
        assert [row["key"] for row in answer["feature"]["items"]] == ["b"]
        listed = await asyncio.to_thread(features.list)
        assert [row["key"] for row in listed["features"][0]["items"]] == ["b"]
        assert {"kind": "feature", "id": "notes", "state": "changed"} in events
        with pytest.raises(ValueError, match="unknown action"):
            await features.act("notes", "nope", None)


async def test_two_panels_register_and_missing_group_falls_back(tmp_path):
    write_feature(tmp_path, "notes", needs=("store",), source=NOTES)
    write_feature(tmp_path, "pins", needs=("store",), source=PINS)
    async with running(tmp_path) as (kernel, features, _events, _host):
        listed = await asyncio.to_thread(features.list)
        assert [item["id"] for item in listed["features"]] == ["notes", "pins"]
        assert [item["group"] for item in listed["features"]] == ["work", "system"]
        assert all(item["order"] == 50 for item in listed["features"])
        assert listed["groups"] == [
            {"id": "work", "title": "Work", "order": 20},
            {"id": "system", "title": "System", "order": 30},
        ]


async def test_a_non_dict_panel_read_is_wrapped(tmp_path):
    write_feature(tmp_path, "scalar", source=SCALAR)
    async with running(tmp_path) as (kernel, features, _events, _host):
        feature = features._features["scalar"]
        assert await asyncio.to_thread(feature.read) == {
            "state": "ready",
            "value": 3,
        }
        listed = await asyncio.to_thread(features.list)
        assert listed["features"][0]["state"] == "ready"
        assert listed["features"][0]["value"] == 3


async def test_a_panel_id_collision_is_refused(tmp_path):
    write_feature(tmp_path, "notes", needs=("store",), source=NOTES)
    features, _events = _features()

    async def write(name: str, value: object) -> None:
        return None

    features.add(Feature(
        id="notes", title="Existing", about="", group="work", order=10,
        read=lambda: {"state": "ready"}, write=write,
    ))
    kernel = Kernel(clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll())
    host = PluginHost(kernel, features)
    try:
        with pytest.raises(ValueError, match="already exists"):
            await host.boot(features_dir=tmp_path)
    finally:
        host.close()
        await kernel.stop()
    assert [item["title"] for item in features.list()["features"]] == ["Existing"]


CALC = '''
async def setup(k):
    async def add(call, args):
        return str(int(args.get("a", 0)) + int(args.get("b", 0)))

    async def boom(call, args):
        raise RuntimeError("nope")

    return {"tools": [
        {"name": "add", "about": "Add two numbers",
         "params": {"type": "object", "properties": {
             "a": {"type": "integer"}, "b": {"type": "integer"}}},
         "effect": "local", "toolsets": ["voice"], "run": add},
        {"name": "boom", "about": "Fail", "params": {"type": "object", "properties": {}},
         "effect": "local", "run": boom},
    ]}
'''


MODEL = '''
async def setup(k):
    async def run(call, args):
        return "ok"

    return {"tools": [
        {"name": "inner", "model": "outer", "about": "Override",
         "params": {"type": "object", "properties": {}}, "run": run},
    ]}
'''


async def test_refresh_loads_a_new_feature_folder_without_reboot(tmp_path):
    kernel = Kernel(clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll())
    features, _events = _features()
    toolbox = Toolbox()
    host = PluginHost(kernel, features, toolbox)
    try:
        await host.boot(features_dir=tmp_path)
        assert not features.has("late")
        assert "late__hi" not in toolbox.verbs()

        write_feature(tmp_path, "late", source=LATE)
        assert await host.refresh() == ["late"]

        listed = await asyncio.to_thread(features.list)
        assert [item["id"] for item in listed["features"]] == ["late"]
        assert listed["features"][0]["value"] == "v1"
        assert "late__hi" in toolbox.verbs()
        assert await toolbox.call("late__hi", {}) == "hi v1"
    finally:
        host.close()
        await kernel.stop()


async def test_refresh_reloads_a_changed_feature_and_removes_stale_entries(tmp_path):
    write_feature(tmp_path, "late", source=LATE)
    kernel = Kernel(clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll())
    features, _events = _features()
    toolbox = Toolbox()
    host = PluginHost(kernel, features, toolbox)
    try:
        await host.boot(features_dir=tmp_path)
        assert await toolbox.call("late__hi", {}) == "hi v1"

        _rewrite_feature(tmp_path, "late", LATE.replace("v1", "v2-longer"))
        assert await host.refresh() == ["late"]

        listed = await asyncio.to_thread(features.list)
        assert listed["features"][0]["value"] == "v2-longer"
        assert await toolbox.call("late__hi", {}) == "hi v2-longer"
        assert "late.hi" in kernel.caps
    finally:
        host.close()
        await kernel.stop()


async def test_refresh_drops_a_removed_feature_folder(tmp_path):
    write_feature(tmp_path, "late", source=LATE)
    kernel = Kernel(clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll())
    features, _events = _features()
    toolbox = Toolbox()
    host = PluginHost(kernel, features, toolbox)
    try:
        await host.boot(features_dir=tmp_path)
        shutil.rmtree(tmp_path / "late")
        await host.refresh()

        assert not features.has("late")
        assert "late__hi" not in toolbox.verbs()
        assert "late.hi" not in kernel.caps
        assert (await asyncio.to_thread(features.list))["features"] == []
    finally:
        host.close()
        await kernel.stop()


async def test_the_feature_watcher_loads_a_feature_written_after_boot(tmp_path):
    kernel = Kernel(clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll())
    features, _events = _features()
    toolbox = Toolbox()
    host = PluginHost(
        kernel, features, toolbox, watch=True, watch_interval=0.01
    )
    try:
        await host.boot(features_dir=tmp_path)
        write_feature(tmp_path, "late", source=LATE)
        for _ in range(100):
            if features.has("late") and "late__hi" in toolbox.verbs():
                break
            await asyncio.sleep(0.01)
        assert features.has("late")
        assert "late__hi" in toolbox.verbs()
    finally:
        await host.aclose()
        await kernel.stop()


async def test_a_broken_new_feature_does_not_break_the_existing_ones(tmp_path):
    write_feature(tmp_path, "late", source=LATE)
    kernel = Kernel(clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll())
    features, _events = _features()
    toolbox = Toolbox()
    host = PluginHost(kernel, features, toolbox)
    try:
        await host.boot(features_dir=tmp_path)
        folder = tmp_path / "broken"
        folder.mkdir()
        (folder / "feature.py").write_text(
            "NAME = 'broken'\ndef setup(:\n", encoding="utf-8"
        )
        assert await host.refresh() == []
        assert features.has("late")
        assert await toolbox.call("late__hi", {}) == "hi v1"
    finally:
        host.close()
        await kernel.stop()


async def test_a_plugin_tool_can_keep_its_plain_model_name(tmp_path):
    write_feature(tmp_path, "aliased", source=MODEL)
    kernel = Kernel(clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll())
    features, _events = _features()
    toolbox = Toolbox()
    host = PluginHost(kernel, features, toolbox)
    try:
        await host.boot(features_dir=tmp_path)

        assert "outer" in toolbox.verbs()
        assert "aliased__inner" not in toolbox.verbs()
        assert toolbox.verbs()["outer"][0]["function"]["name"] == "outer"
        assert await toolbox.call("outer", {}) == "ok"
    finally:
        host.close()
        await kernel.stop()


async def test_a_plugin_tool_is_offered_called_and_filtered_by_toolset(tmp_path):
    write_feature(tmp_path, "calc", source=CALC)
    kernel = Kernel(clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll())
    features, _events = _features()
    toolbox = Toolbox()
    host = PluginHost(kernel, features, toolbox)
    try:
        await host.boot(features_dir=tmp_path)

        verbs = toolbox.verbs()
        assert "calc__add" in verbs
        schema, _handler = verbs["calc__add"]
        assert schema["function"]["name"] == "calc__add"
        assert await toolbox.call("calc__add", {"a": 2, "b": 3}) == "5"
        assert "nope" in await toolbox.call("calc__boom", {})
        assert "calc__add" in toolbox.allowed_names("voice")
        assert "calc__add" in toolbox.verbs(toolset="voice")
        assert "calc__add" not in toolbox.verbs(toolset="research")
        assert toolbox.lookup("calc__add") is True
        assert await toolbox.view().call("calc__add", {"a": 1, "b": 2}) == "3"
    finally:
        host.close()
        await kernel.stop()


class _PartsStub:
    async def call_channel(self, channel: str, name: str, args: dict) -> dict:
        return {"ok": True, "result": "ok"}


class _SessionsStub:
    active = "s1"

    def read(self, session: str) -> list[dict]:
        return [{"id": f"{session}/1", "text": "hello", "role": "assistant"}]

    def listed(self) -> list[dict]:
        return [{"id": "s1"}]

    def message(self, session: str, n: int) -> dict | None:
        return {"id": f"{session}/{n}", "text": "hello", "role": "assistant"}


class _RunsStub:
    def recent(self, limit: int = 60) -> list:
        return []


async def test_the_shipped_pins_feature_wires_tools_and_panel(tmp_path):
    import heare.features as features_pkg

    kernel = Kernel(clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll(),
                    services={"sessions": _SessionsStub(), "parts": _PartsStub(),
                              "chat": ChatStub(), "memory": object(),
                              "show": object(), "jobs": object(), "delegate": object(),
                              "memory_tool": object(), "skills": object(),
                              "settings": Settings(path=tmp_path / "config.toml"),
                              "runs": _RunsStub()})
    features, _events = _features()
    toolbox = Toolbox()
    host = PluginHost(kernel, features, toolbox)
    try:
        await host.boot(features_dir=Path(features_pkg.__file__).parent)

        verbs = toolbox.verbs()
        assert "pin" in verbs and "pins" in verbs
        assert "pin" in toolbox.allowed_names("voice")
        assert "pins" in [item["id"] for item in features.list()["features"]]
        assert "mcp__native_hands__run" in verbs
        assert "mcp__native_hands__read_file" in toolbox.allowed_names("research")
        assert "mcp__native_hands__run" not in toolbox.allowed_names("research")
        assert toolbox.tier("mcp__native_hands__run") == "exec"
        assert toolbox.tier("mcp__native_hands__read_file") == "read"
        assert await toolbox.call("mcp__native_hands__run", {"command": "echo hi"}) == "ok"
    finally:
        host.close()
        await kernel.stop()
