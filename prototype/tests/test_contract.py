"""Contract suite for the prototype kernel: the invariants from DESIGN.md."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from kernel.adapters import (
    AllowAll, DenyAll, FakeClock, FsBackend, MemoryBackend, ScriptedApprover,
)
from kernel.context import CallContext, Failed, Failure, Ok
from kernel.core import Kernel
from support import FEATURES, KINDS, boot, local_epoch, settle, write_feature


async def test_shipped_features_expose_tools_and_panel():
    catalog: list[dict] = []
    kernel = Kernel(
        clock=FakeClock(local_epoch(2026, 12, 19, 8, 0)),
        backend=MemoryBackend(),
        approver=AllowAll(),
    )
    kernel.bus.on("surface", "model.tool", lambda ctx, data: catalog.append(data))
    await kernel.boot(kinds_dir=KINDS, features_dir=FEATURES)
    await settle()

    assert {"reminders.remind", "pin.pin", "pin.pins"} <= {c["name"] for c in catalog}
    assert "reminders.panel.read" in kernel.caps.names()
    assert "reminders.panel.act" in kernel.caps.names()
    assert kernel.caps.owners()["reminders.remind"] == "reminders"
    await kernel.stop()


async def test_panel_read_and_act_roundtrip():
    kernel = await boot()
    res = await kernel.bus.call("reminders.panel.read", {}, ctx=CallContext(trace="t1"))
    assert isinstance(res, Ok) and res.value["items"] == []

    res = await kernel.bus.call(
        "reminders.remind",
        {"text": "drink water", "when": "09:00"},
        ctx=CallContext(trace="t2", channel="voice"),
    )
    assert isinstance(res, Ok)

    res = await kernel.bus.call("reminders.panel.read", {}, ctx=CallContext(trace="t3"))
    items = res.value["items"]
    assert [item["text"] for item in items] == ["drink water"]
    assert items[0]["to"] == "voice"

    res = await kernel.bus.call(
        "reminders.panel.act", {"name": "delete", "value": items[0]["id"]},
        ctx=CallContext(trace="t4"),
    )
    assert isinstance(res, Ok)
    res = await kernel.bus.call("reminders.panel.read", {}, ctx=CallContext(trace="t5"))
    assert res.value["items"] == []
    await kernel.stop()


async def test_timer_fires_with_trace_and_survives_restart():
    backend = MemoryBackend()
    nine = local_epoch(2026, 12, 19, 9, 0)

    kernel = await boot(clock=FakeClock(local_epoch(2026, 12, 19, 8, 0)), backend=backend)
    res = await kernel.bus.call(
        "reminders.remind", {"text": "drink water", "when": "09:00"},
        ctx=CallContext(trace="trace-77", channel="voice"),
    )
    assert isinstance(res, Ok)
    await kernel.stop()

    clock2 = FakeClock(local_epoch(2026, 12, 19, 8, 30))
    kernel2 = await boot(clock=clock2, backend=backend)
    said: list[tuple[dict, CallContext]] = []
    kernel2.bus.on("probe", "say.voice", lambda ctx, data: said.append((data, ctx)))
    clock2.advance_to(nine + 1)
    await settle()

    assert [data["text"] for data, _ in said] == ["drink water"]
    assert said[0][1].trace == "trace-77"
    assert kernel2.timers.pending("reminders") == []

    clock2.advance_to(nine + 100)
    await settle()
    assert len(said) == 1
    await kernel2.stop()


async def test_overdue_timer_fires_once_on_boot():
    backend = MemoryBackend()
    kernel = await boot(backend=backend)
    await kernel.bus.call(
        "reminders.remind", {"text": "water", "when": "09:00"},
        ctx=CallContext(trace="tr-9", channel="voice"),
    )
    await kernel.stop()

    clock2 = FakeClock(local_epoch(2026, 12, 19, 9, 30))
    kernel2 = Kernel(clock=clock2, backend=backend, approver=AllowAll())
    said: list[dict] = []
    kernel2.bus.on("probe", "say.voice", lambda ctx, data: said.append(data))
    await kernel2.boot(kinds_dir=KINDS, features_dir=FEATURES)
    await settle()

    assert [data["text"] for data in said] == ["water"]
    assert kernel2.timers.pending() == []
    clock2.advance_to(local_epoch(2026, 12, 19, 10, 0))
    await settle()
    assert len(said) == 1
    await kernel2.stop()


DANGER = '''
async def setup(k):
    store = k.store()

    async def burn(call, args):
        store.put("ran", True)
        return "burned"

    return {"tools": [{"name": "burn", "about": "Do a world change", "params": {},
                       "effect": "change", "run": burn}]}
'''


async def test_gate_is_default_deny_and_checks_before_code(tmp_path):
    write_feature(tmp_path, "danger", needs=("store",), source=DANGER)
    kernel = await boot(tmp_path, approver=DenyAll())

    res = await kernel.bus.call("danger.burn", {}, ctx=CallContext(trace="t1"))

    assert isinstance(res, Failed) and res.kind == Failure.DENIED
    assert kernel.backend.load("danger/") == {}
    await kernel.stop()


async def test_gate_allows_when_approver_says_yes(tmp_path):
    write_feature(tmp_path, "danger", needs=("store",), source=DANGER)
    approver = ScriptedApprover(True)
    kernel = await boot(tmp_path, approver=approver)

    res = await kernel.bus.call("danger.burn", {"n": 1}, ctx=CallContext(trace="t2"))

    assert isinstance(res, Ok) and res.value == "burned"
    assert [request.capability for request in approver.requests] == ["danger.burn"]
    assert kernel.backend.load("danger/") == {"ran": True}
    await kernel.stop()


BROKEN = '''
async def setup(k):
    async def boom(call, args):
        raise RuntimeError("kaboom")

    async def fine(call, args):
        return "still here"

    return {"tools": [
        {"name": "boom", "about": "Fails", "params": {}, "effect": "local", "run": boom},
        {"name": "fine", "about": "Works", "params": {}, "effect": "local", "run": fine},
    ]}
'''


async def test_a_failing_handler_is_isolated(tmp_path):
    write_feature(tmp_path, "broken", needs=(), source=BROKEN)
    kernel = await boot(tmp_path)

    res = await kernel.bus.call("broken.boom", {}, ctx=CallContext(trace="t1"))
    assert isinstance(res, Failed) and res.kind == Failure.ERROR and "kaboom" in res.message
    assert "kaboom" in (kernel.features["broken"].trouble or "")

    res = await kernel.bus.call("broken.fine", {}, ctx=CallContext(trace="t2"))
    assert res == Ok("still here")
    await kernel.stop()


SLOW = '''
import asyncio

async def setup(k):
    async def slow(call, args):
        await asyncio.sleep(10)
        return "late"

    return {"tools": [{"name": "slow", "about": "Slow", "params": {},
                       "effect": "local", "within": 0.01, "run": slow}]}
'''


async def test_slow_capability_times_out(tmp_path):
    write_feature(tmp_path, "slow", needs=(), source=SLOW)
    kernel = await boot(tmp_path)

    res = await kernel.bus.call("slow.slow", {}, ctx=CallContext(trace="t1"))

    assert isinstance(res, Failed) and res.kind == Failure.TIMEOUT
    await kernel.stop()


FIFO = '''
async def setup(k):
    store = k.store()

    async def ping(call, data):
        store.put(str(data["n"]), call.trace)

    return {"on": {"ping": ping}}
'''


async def test_post_is_not_inline_and_runs_fifo(tmp_path):
    write_feature(tmp_path, "fifo", needs=("events", "store"), source=FIFO)
    kernel = await boot(tmp_path)

    await kernel.bus.post("ping", {"n": 1}, ctx=CallContext(trace="a"))
    await kernel.bus.post("ping", {"n": 2}, ctx=CallContext(trace="b"))

    assert kernel.backend.load("fifo/") == {}
    await settle()
    data = kernel.backend.load("fifo/")
    assert list(data) == ["1", "2"]
    assert list(data.values()) == ["a", "b"]

    assert await kernel.bus.post("nobody.here", {}, ctx=CallContext(trace="c")) == 0
    assert ("nobody.here", "c") in kernel.bus.unmatched
    await kernel.stop()


async def test_unknown_section_is_rejected(tmp_path):
    write_feature(tmp_path, "weird", source='async def setup(k):\n    return {"weird": []}\n')
    with pytest.raises(ValueError, match="unknown section"):
        await boot(tmp_path)


async def test_duplicate_tool_name_is_rejected(tmp_path):
    source = '''
async def setup(k):
    async def run(call, args):
        return "x"

    tool = {"name": "dup", "about": "Same", "params": {}, "effect": "local", "run": run}
    return {"tools": [tool, dict(tool)]}
'''
    write_feature(tmp_path, "dup", needs=(), source=source)
    with pytest.raises(ValueError, match="already belongs"):
        await boot(tmp_path)


async def test_bad_tool_name_is_rejected(tmp_path):
    source = '''
async def setup(k):
    async def run(call, args):
        return "x"

    return {"tools": [{"name": "Bad Name", "about": "Nope", "params": {},
                       "effect": "local", "run": run}]}
'''
    write_feature(tmp_path, "bad", needs=(), source=source)
    with pytest.raises(ValueError, match="bad tool name"):
        await boot(tmp_path)


async def test_emits_typo_is_rejected(tmp_path):
    write_feature(
        tmp_path, "ghost",
        source='async def setup(k):\n    return {"emits": ["ghost.event"]}\n',
    )
    with pytest.raises(ValueError, match="nobody listens"):
        await boot(tmp_path)


async def test_undeclared_role_is_denied(tmp_path):
    write_feature(
        tmp_path, "thief", needs=("events",),
        source="async def setup(k):\n    k.store()\n    return {}\n",
    )
    with pytest.raises(PermissionError):
        await boot(tmp_path)


async def test_store_survives_restart(tmp_path):
    data_dir = tmp_path / "data"
    kernel = await boot(backend=FsBackend(data_dir))
    res = await kernel.bus.call(
        "pin.pin", {"name": "k", "text": "v"}, ctx=CallContext(trace="t1")
    )
    assert isinstance(res, Ok)
    await kernel.stop()

    kernel2 = await boot(backend=FsBackend(data_dir))
    res = await kernel2.bus.call("pin.pins", {}, ctx=CallContext(trace="t2"))
    assert res == Ok({"k": "v"})
    await kernel2.stop()


async def test_new_feature_needs_no_kernel_changes(tmp_path):
    write_feature(tmp_path, "echo", needs=(), source='''
async def setup(k):
    async def say(call, args):
        return str(args.get("text") or "")

    return {"tools": [{"name": "echo", "about": "Echo text", "params": {},
                       "effect": "local", "run": say}]}
''')
    kernel = await boot(tmp_path)
    res = await kernel.bus.call("echo.echo", {"text": "hi"}, ctx=CallContext(trace="t1"))
    assert res == Ok("hi")
    await kernel.stop()


def test_kernel_names_no_features_or_kinds():
    text = "\n".join(
        path.read_text(encoding="utf-8") for path in sorted((KINDS.parent / "kernel").glob("*.py"))
    )
    for word in ("reminders", "pin", "tool", "panel"):
        assert re.search(rf"\b{word}\b", text, re.IGNORECASE) is None, word


def test_feature_folders_do_not_know_each_other():
    folders = [path.name for path in Path(FEATURES).iterdir() if path.is_dir()]
    for folder in folders:
        source = (Path(FEATURES) / folder / "feature.py").read_text(encoding="utf-8")
        for other in folders:
            if other != folder:
                assert re.search(rf"\b{re.escape(other)}\b", source) is None, (folder, other)
