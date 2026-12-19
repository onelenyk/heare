"""Contract tests for the plugin kernel: the invariants from prototype/PLAN.md."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any

import pytest

from heare.plugins import CallContext, Failed, Failure, Kernel, Ok
from heare.plugins.adapters import AllowAll, DenyAll, FsBackend, MemoryBackend

PLUGINS = Path(__file__).resolve().parents[2] / "packages" / "heare" / "heare" / "plugins"

REMINDERS = '''
import time


def _next_at(now: float, hhmm: str) -> float:
    hour, minute = (int(part) for part in hhmm.split(":"))
    local = time.localtime(now)
    target = time.mktime(
        (local.tm_year, local.tm_mon, local.tm_mday, hour, minute, 0, 0, 0, -1))
    if target <= now:
        target += 86400
    return target


async def setup(k):
    store = k.store("reminders")

    async def remind(call, args):
        text = str(args.get("text") or "").strip()
        when = str(args.get("when") or "")
        if not text or not when:
            return "A reminder needs text and time (HH:MM)."
        at = _next_at(k.now(), when)
        rid = f"r{int(at)}-{len(await store.all())}"
        item = {"id": rid, "at": at, "text": text, "to": call.channel or "voice"}
        await store.put(rid, item)
        await k.at(at, "reminders.fire", {"id": rid}, call=call)
        return f"Remind at {when}."

    async def fire(call, data):
        item = await store.get(data["id"])
        if item is None:
            return
        await k.say(item["text"], to=item["to"], call=call)
        await store.remove(item["id"])

    async def read_panel():
        rows = sorted((await store.all()).values(), key=lambda row: row["at"])
        return {"state": "ready", "items": rows}

    async def act(name, value):
        if name == "delete":
            await store.remove(str(value))
            return {"ok": True}
        raise ValueError(f"unknown action: {name}")

    return {
        "tools": [{
            "name": "remind",
            "about": "Set a reminder for a local time HH:MM",
            "params": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "when": {"type": "string"}},
            },
            "effect": "local",
            "run": remind,
        }],
        "on": {"reminders.fire": fire},
        "panel": {"title": "Reminders", "group": "work",
                  "read": read_panel, "act": act},
        "emits": ["reminders.fire", "say.voice"],
    }
'''

PIN = '''
async def setup(k):
    store = k.store()

    async def pin(call, args):
        name = str(args.get("name") or "").strip()
        if not name:
            return "A pin needs a name."
        await store.put(name, str(args.get("text") or ""))
        return f"Pinned {name}."

    async def pins(call, args):
        return await store.all()

    return {"tools": [
        {"name": "pin", "about": "Pin a short note by name",
         "params": {"type": "object", "properties": {
             "name": {"type": "string"}, "text": {"type": "string"}}},
         "effect": "local", "run": pin},
        {"name": "pins", "about": "List pinned notes",
         "params": {"type": "object", "properties": {}},
         "effect": "local", "run": pins},
    ]}
'''

DANGER = '''
async def setup(k):
    store = k.store()

    async def burn(call, args):
        await store.put("ran", True)
        return "burned"

    return {"tools": [{"name": "burn", "about": "Do a world change",
                       "params": {}, "effect": "change", "run": burn}]}
'''

BROKEN = '''
async def setup(k):
    async def boom(call, args):
        raise RuntimeError("kaboom")

    async def fine(call, args):
        return "still here"

    return {"tools": [
        {"name": "boom", "about": "Fails", "params": {},
         "effect": "local", "run": boom},
        {"name": "fine", "about": "Works", "params": {},
         "effect": "local", "run": fine},
    ]}
'''

SLOW = '''
import asyncio

async def setup(k):
    async def slow(call, args):
        await asyncio.sleep(10)
        return "late"

    return {"tools": [{"name": "slow", "about": "Slow", "params": {},
                       "effect": "local", "within": 0.01, "run": slow}]}
'''

FIFO = '''
async def setup(k):
    store = k.store()

    async def ping(call, data):
        await store.put(str(data["n"]), call.trace)

    return {"on": {"fifo.ping": ping}}
'''


class FakeClock:
    """Virtual time: sleep returns only once advance_to() passes its deadline."""

    def __init__(self, start: float) -> None:
        self._now = float(start)
        self._waiters: list[tuple[float, asyncio.Future[None]]] = []

    def now(self) -> float:
        return self._now

    async def sleep(self, seconds: float) -> None:
        if seconds <= 0:
            await asyncio.sleep(0)
            return
        future = asyncio.get_running_loop().create_future()
        self._waiters.append((self._now + seconds, future))
        await future

    def advance_to(self, when: float) -> None:
        self._now = max(self._now, float(when))
        rest: list[tuple[float, asyncio.Future[None]]] = []
        for deadline, future in self._waiters:
            if deadline <= self._now:
                if not future.done():
                    future.set_result(None)
            else:
                rest.append((deadline, future))
        self._waiters = rest


class ScriptedApprover:
    """Answers in order; an exhausted script denies."""

    def __init__(self, *answers: bool) -> None:
        self._answers = list(answers)
        self.requests: list[Any] = []

    async def allow(self, request: Any) -> bool:
        self.requests.append(request)
        return self._answers.pop(0) if self._answers else False


def epoch(year: int, month: int, day: int, hour: int, minute: int = 0) -> float:
    return time.mktime((year, month, day, hour, minute, 0, 0, 0, -1))


async def settle(turns: int = 80) -> None:
    for _ in range(turns):
        await asyncio.sleep(0)


def write_feature(root: Path, name: str, *, needs: tuple[str, ...] = (),
                  source: str, about: str = "test feature") -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    header = f"NAME = {name!r}\nABOUT = {about!r}\nNEEDS = {needs!r}\n\n"
    (folder / "feature.py").write_text(header + source, encoding="utf-8")
    return folder


async def boot(features_dir: Path, *, clock: FakeClock | None = None,
               backend: Any = None, approver: Any = None,
               services: dict[str, Any] | None = None) -> Kernel:
    kernel = Kernel(
        clock=clock or FakeClock(epoch(2026, 12, 19, 8, 0)),
        backend=backend or MemoryBackend(),
        approver=approver,
        services=services,
    )
    await kernel.boot(features_dir=features_dir)
    return kernel


async def test_boot_publishes_catalog_panel_and_capabilities(tmp_path):
    write_feature(tmp_path, "reminders", needs=("events", "time", "store"),
                  source=REMINDERS)
    catalog: list[dict] = []
    panels: list[dict] = []
    kernel = Kernel(clock=FakeClock(epoch(2026, 12, 19, 8, 0)),
                    backend=MemoryBackend(), approver=AllowAll())
    kernel.on("model.tool", lambda ctx, data: catalog.append(data))
    kernel.on("page.panel", lambda ctx, data: panels.append(data))
    await kernel.boot(features_dir=tmp_path)
    await settle()

    assert [entry["name"] for entry in catalog] == ["reminders.remind"]
    assert catalog[0]["parameters"]["type"] == "object"
    assert panels[0]["id"] == "reminders" and panels[0]["title"] == "Reminders"
    assert kernel.capability_names() == [
        "reminders.panel.act", "reminders.panel.read", "reminders.remind",
    ]
    assert kernel.capability_owners()["reminders.remind"] == "reminders"
    await kernel.stop()


async def test_panel_read_and_act_roundtrip(tmp_path):
    write_feature(tmp_path, "reminders", needs=("events", "time", "store"),
                  source=REMINDERS)
    kernel = await boot(tmp_path, approver=AllowAll())

    res = await kernel.call("reminders.panel.read", {}, ctx=CallContext(trace="t1"))
    assert res == Ok({"state": "ready", "items": []})

    res = await kernel.call("reminders.remind",
                            {"text": "drink water", "when": "09:00"},
                            ctx=CallContext(trace="t2", channel="voice"))
    assert isinstance(res, Ok)

    res = await kernel.call("reminders.panel.read", {}, ctx=CallContext(trace="t3"))
    assert isinstance(res, Ok)
    items = res.value["items"]
    assert [(item["text"], item["to"]) for item in items] == [("drink water", "voice")]

    res = await kernel.call("reminders.panel.act",
                            {"name": "delete", "value": items[0]["id"]},
                            ctx=CallContext(trace="t4"))
    assert isinstance(res, Ok)
    res = await kernel.call("reminders.panel.read", {}, ctx=CallContext(trace="t5"))
    assert res == Ok({"state": "ready", "items": []})
    await kernel.stop()


async def test_timer_fires_with_trace_and_survives_restart(tmp_path):
    write_feature(tmp_path, "reminders", needs=("events", "time", "store"),
                  source=REMINDERS)
    backend = MemoryBackend()
    nine = epoch(2026, 12, 19, 9, 0)

    kernel = await boot(tmp_path, clock=FakeClock(epoch(2026, 12, 19, 8, 0)),
                        backend=backend, approver=AllowAll())
    res = await kernel.call("reminders.remind",
                            {"text": "drink water", "when": "09:00"},
                            ctx=CallContext(trace="trace-77", channel="voice"))
    assert isinstance(res, Ok)
    await kernel.stop()

    clock2 = FakeClock(epoch(2026, 12, 19, 8, 30))
    kernel2 = await boot(tmp_path, clock=clock2, backend=backend, approver=AllowAll())
    said: list[tuple[dict, CallContext]] = []
    kernel2.on("say.voice", lambda ctx, data: said.append((data, ctx)))
    clock2.advance_to(nine + 1)
    await settle()

    assert [data["text"] for data, _ in said] == ["drink water"]
    assert said[0][1].trace == "trace-77"
    assert kernel2.timers.pending("reminders") == []

    clock2.advance_to(nine + 100)
    await settle()
    assert len(said) == 1
    await kernel2.stop()


async def test_overdue_timer_fires_once_on_boot(tmp_path):
    write_feature(tmp_path, "reminders", needs=("events", "time", "store"),
                  source=REMINDERS)
    backend = MemoryBackend()
    kernel = await boot(tmp_path, backend=backend, approver=AllowAll())
    await kernel.call("reminders.remind", {"text": "water", "when": "09:00"},
                      ctx=CallContext(trace="tr-9", channel="voice"))
    await kernel.stop()

    clock2 = FakeClock(epoch(2026, 12, 19, 9, 30))
    kernel2 = Kernel(clock=clock2, backend=backend, approver=AllowAll())
    said: list[dict] = []
    kernel2.on("say.voice", lambda ctx, data: said.append(data))
    await kernel2.boot(features_dir=tmp_path)
    await settle()

    assert [data["text"] for data in said] == ["water"]
    assert kernel2.timers.pending() == []
    clock2.advance_to(epoch(2026, 12, 19, 10, 0))
    await settle()
    assert len(said) == 1
    await kernel2.stop()


async def test_gate_is_default_deny_and_checks_before_code(tmp_path):
    write_feature(tmp_path, "danger", needs=("store",), source=DANGER)
    kernel = await boot(tmp_path, approver=DenyAll())

    res = await kernel.call("danger.burn", {}, ctx=CallContext(trace="t1"))

    assert isinstance(res, Failed) and res.kind == Failure.DENIED
    assert kernel.backend.load("danger/") == {}
    await kernel.stop()


async def test_gate_allows_when_approver_says_yes(tmp_path):
    write_feature(tmp_path, "danger", needs=("store",), source=DANGER)
    approver = ScriptedApprover(True)
    kernel = await boot(tmp_path, approver=approver)

    res = await kernel.call("danger.burn", {"n": 1}, ctx=CallContext(trace="t2"))

    assert isinstance(res, Ok) and res.value == "burned"
    assert [request.capability for request in approver.requests] == ["danger.burn"]
    assert kernel.backend.load("danger/") == {"ran": True}
    await kernel.stop()


async def test_a_failing_handler_is_isolated(tmp_path):
    write_feature(tmp_path, "broken", source=BROKEN)
    kernel = await boot(tmp_path)

    res = await kernel.call("broken.boom", {}, ctx=CallContext(trace="t1"))
    assert isinstance(res, Failed) and res.kind == Failure.ERROR
    assert "kaboom" in res.message
    assert "kaboom" in (kernel.features["broken"].trouble or "")

    res = await kernel.call("broken.fine", {}, ctx=CallContext(trace="t2"))
    assert res == Ok("still here")
    await kernel.stop()


async def test_slow_capability_times_out(tmp_path):
    write_feature(tmp_path, "slow", source=SLOW)
    kernel = await boot(tmp_path)

    res = await kernel.call("slow.slow", {}, ctx=CallContext(trace="t1"))

    assert isinstance(res, Failed) and res.kind == Failure.TIMEOUT
    await kernel.stop()


async def test_post_is_not_inline_and_runs_fifo(tmp_path):
    write_feature(tmp_path, "fifo", needs=("events", "store"), source=FIFO)
    kernel = await boot(tmp_path)

    await kernel.post("fifo.ping", {"n": 1}, ctx=CallContext(trace="a"))
    await kernel.post("fifo.ping", {"n": 2}, ctx=CallContext(trace="b"))

    assert kernel.backend.load("fifo/") == {}
    await settle()
    data = kernel.backend.load("fifo/")
    assert list(data) == ["1", "2"]
    assert list(data.values()) == ["a", "b"]

    assert await kernel.post("nobody.here", {}, ctx=CallContext(trace="c")) == 0
    assert ("nobody.here", "c") in kernel.bus.unmatched
    await kernel.stop()


async def test_unknown_section_is_rejected(tmp_path):
    write_feature(tmp_path, "weird",
                  source='async def setup(k):\n    return {"weird": []}\n')
    with pytest.raises(ValueError, match="unknown section"):
        await boot(tmp_path)


async def test_duplicate_tool_name_is_rejected(tmp_path):
    source = '''
async def setup(k):
    async def run(call, args):
        return "x"

    tool = {"name": "dup", "about": "Same", "params": {},
            "effect": "local", "run": run}
    return {"tools": [tool, dict(tool)]}
'''
    write_feature(tmp_path, "dup", source=source)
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
    write_feature(tmp_path, "bad", source=source)
    with pytest.raises(ValueError, match="bad tool name"):
        await boot(tmp_path)


async def test_emits_typo_is_rejected(tmp_path):
    write_feature(tmp_path, "ghost",
                  source='async def setup(k):\n    return {"emits": ["ghost.event"]}\n')
    with pytest.raises(ValueError, match="nobody listens"):
        await boot(tmp_path)


async def test_undeclared_role_is_denied(tmp_path):
    write_feature(tmp_path, "thief", needs=("events",),
                  source="async def setup(k):\n    k.store()\n    return {}\n")
    with pytest.raises(PermissionError):
        await boot(tmp_path)


async def test_store_survives_restart_with_fs_backend(tmp_path):
    write_feature(tmp_path, "pin", needs=("store",), source=PIN)
    data_dir = tmp_path / "data"
    kernel = await boot(tmp_path, backend=FsBackend(data_dir), approver=AllowAll())
    res = await kernel.call("pin.pin", {"name": "k", "text": "v"},
                            ctx=CallContext(trace="t1"))
    assert isinstance(res, Ok)
    await kernel.stop()

    kernel2 = await boot(tmp_path, backend=FsBackend(data_dir), approver=AllowAll())
    res = await kernel2.call("pin.pins", {}, ctx=CallContext(trace="t2"))
    assert res == Ok({"k": "v"})
    await kernel2.stop()


async def test_new_feature_needs_no_kernel_changes(tmp_path):
    write_feature(tmp_path, "echo", source='''
async def setup(k):
    async def say(call, args):
        return str(args.get("text") or "")

    return {"tools": [{"name": "echo", "about": "Echo text", "params": {},
                       "effect": "local", "run": say}]}
''')
    kernel = await boot(tmp_path)
    res = await kernel.call("echo.echo", {"text": "hi"}, ctx=CallContext(trace="t1"))
    assert res == Ok("hi")
    await kernel.stop()


def test_kernel_core_names_no_kinds_or_features():
    text = "\n".join(
        (PLUGINS / name).read_text(encoding="utf-8")
        for name in ("kernel.py", "scope.py", "context.py")
    )
    for word in ("tool", "panel", "reminders", "pin"):
        assert re.search(rf"\b{word}\b", text, re.IGNORECASE) is None, word


async def test_a_wired_service_is_reachable_only_when_declared(tmp_path):
    write_feature(tmp_path, "reader", needs=("events", "sessions"), source='''
async def setup(k):
    sessions = k.service("sessions")

    async def count(call, args):
        return len(sessions["rows"]())

    return {"tools": [{"name": "count", "about": "Count rows", "params": {},
                       "effect": "local", "run": count}]}
''')
    service = {"rows": lambda: [{"id": "s1/1"}]}

    kernel = await boot(tmp_path, services={"sessions": service})
    res = await kernel.call("reader.count", {}, ctx=CallContext(trace="t1"))
    assert res == Ok(1)
    await kernel.stop()

    kernel = Kernel(backend=MemoryBackend(), approver=AllowAll())
    with pytest.raises(ValueError, match="unknown needs"):
        await kernel.boot(features_dir=tmp_path)


class BlockingApprover:
    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def allow(self, request: Any) -> bool:
        self.entered.set()
        await self.release.wait()
        return True


PANEL_GATE = '''
async def setup(k):
    store = k.store()

    def read():
        return {"state": "ready", "items": []}

    async def act(name, value):
        await store.put(str(value), True)
        return {"ok": True}

    return {"panel": {"title": "Gate", "read": read, "act": act}}
'''


async def test_panel_act_defaults_to_change_and_is_gated(tmp_path):
    write_feature(tmp_path, "panelgate", needs=("store",), source=PANEL_GATE)
    kernel = await boot(tmp_path, approver=DenyAll())

    res = await kernel.call("panelgate.panel.act",
                            {"name": "touch", "value": "x"},
                            ctx=CallContext(trace="t1"))
    assert isinstance(res, Failed) and res.kind == Failure.DENIED
    assert kernel.backend.load("panelgate/") == {}
    await kernel.stop()

    approver = ScriptedApprover(True)
    kernel = await boot(tmp_path, approver=approver)
    res = await kernel.call("panelgate.panel.act",
                            {"name": "touch", "value": "x"},
                            ctx=CallContext(trace="t2"))
    assert isinstance(res, Ok)
    assert [r.capability for r in approver.requests] == ["panelgate.panel.act"]
    assert kernel.backend.load("panelgate/") == {"x": True}
    await kernel.stop()


async def test_call_before_boot_finishes_is_unavailable(tmp_path):
    write_feature(tmp_path, "alpha", source='''
async def setup(k):
    async def poke(call, args):
        return "ran"

    return {"tools": [{"name": "poke", "about": "Poke", "params": {},
                       "effect": "local", "run": poke}]}
''')
    write_feature(tmp_path, "beta", needs=("gate",), source='''
async def setup(k):
    await k.service("gate").wait()
    return {}
''')
    gate = asyncio.Event()
    kernel = Kernel(backend=MemoryBackend(), approver=DenyAll(),
                    services={"gate": gate})
    task = asyncio.create_task(kernel.boot(features_dir=tmp_path))
    await settle()

    res = await kernel.call("alpha.poke", {}, ctx=CallContext(trace="t1"))
    assert isinstance(res, Failed) and res.kind == Failure.UNAVAILABLE
    gate.set()
    await task
    res = await kernel.call("alpha.poke", {}, ctx=CallContext(trace="t2"))
    assert res == Ok("ran")
    await kernel.stop()


async def test_stop_closes_the_bus_and_refuses_post(tmp_path):
    kernel = await boot(tmp_path)
    await kernel.stop()

    assert kernel.bus.is_open is False
    with pytest.raises(RuntimeError):
        await kernel.post("x", {})
    res = await kernel.call("missing.thing", {}, ctx=CallContext(trace="t1"))
    assert isinstance(res, Failed) and res.kind == Failure.UNAVAILABLE


async def test_stop_during_approval_cancels_the_call(tmp_path):
    write_feature(tmp_path, "danger", needs=("store",), source=DANGER)
    approver = BlockingApprover()
    kernel = await boot(tmp_path, approver=approver)

    call = asyncio.create_task(
        kernel.call("danger.burn", {}, ctx=CallContext(trace="t1")))
    await asyncio.wait_for(approver.entered.wait(), 1)
    await kernel.stop()
    approver.release.set()
    res = await call

    assert isinstance(res, Failed) and res.kind == Failure.CANCELLED
    assert kernel.backend.load("danger/") == {}


async def test_two_store_handles_do_not_clobber(tmp_path):
    write_feature(tmp_path, "handles", needs=("store",), source='''
async def setup(k):
    async def both(call, args):
        first = k.store("same")
        second = k.store("same")
        await first.put("a", 1)
        await second.put("b", 2)
        return await first.all()

    return {"tools": [{"name": "both", "about": "Two handles", "params": {},
                       "effect": "local", "run": both}]}
''')
    kernel = await boot(tmp_path)
    res = await kernel.call("handles.both", {}, ctx=CallContext(trace="t1"))
    assert res == Ok({"a": 1, "b": 2})
    await kernel.stop()


async def test_failed_boot_rolls_back_bus_and_timers(tmp_path):
    write_feature(tmp_path, "early", needs=("events", "time"), source='''
async def setup(k):
    await k.at(k.now() + 3600, "early.later", {})

    async def later(call, data):
        return None

    return {"on": {"early.later": later}}
''')
    write_feature(tmp_path, "bad", source='''
async def setup(k):
    raise RuntimeError("nope")
''')
    kernel = Kernel(clock=FakeClock(epoch(2026, 12, 19, 8, 0)),
                    backend=MemoryBackend(), approver=DenyAll())
    with pytest.raises(RuntimeError, match="nope"):
        await kernel.boot(features_dir=tmp_path)

    assert kernel.bus.is_open is False
    assert kernel.timers.pending() == []
    assert not kernel.bus._tasks
    await kernel.stop()


async def test_timer_ids_do_not_collide_across_restart(tmp_path):
    write_feature(tmp_path, "reminders", needs=("events", "time", "store"),
                  source=REMINDERS)
    backend = MemoryBackend()
    kernel = await boot(tmp_path, clock=FakeClock(epoch(2026, 12, 19, 8, 0)),
                        backend=backend, approver=AllowAll())
    await kernel.call("reminders.remind", {"text": "a", "when": "09:00"},
                      ctx=CallContext(trace="t1"))
    await kernel.stop()

    clock2 = FakeClock(epoch(2026, 12, 19, 8, 30))
    kernel2 = await boot(tmp_path, clock=clock2, backend=backend,
                         approver=AllowAll())
    await kernel2.call("reminders.remind", {"text": "b", "when": "10:00"},
                       ctx=CallContext(trace="t2"))
    rows = kernel2.timers.pending("reminders")
    assert len(rows) == 2 and len({r["id"] for r in rows}) == 2
    await kernel2.stop()


async def test_timer_stop_leaves_no_live_sleepers(tmp_path):
    write_feature(tmp_path, "reminders", needs=("events", "time", "store"),
                  source=REMINDERS)
    clock = FakeClock(epoch(2026, 12, 19, 8, 0))
    kernel = await boot(tmp_path, clock=clock, approver=AllowAll())
    await kernel.call("reminders.remind", {"text": "a", "when": "09:00"},
                      ctx=CallContext(trace="t1"))
    await settle()
    await kernel.stop()
    await settle()

    assert [future for _, future in clock._waiters if not future.done()] == []


async def test_handler_cancelled_error_does_not_kill_mailbox(tmp_path):
    write_feature(tmp_path, "canceller", needs=("events", "store"), source='''
import asyncio

async def setup(k):
    store = k.store()

    async def on_fire(call, data):
        await store.put(str(data["n"]), True)
        if data["n"] == 1:
            raise asyncio.CancelledError()

    return {"on": {"canceller.fire": on_fire}}
''')
    kernel = await boot(tmp_path)
    await kernel.post("canceller.fire", {"n": 1}, ctx=CallContext(trace="a"))
    await kernel.post("canceller.fire", {"n": 2}, ctx=CallContext(trace="b"))
    await settle()

    assert kernel.backend.load("canceller/") == {"1": True, "2": True}
    await kernel.stop()


async def test_emits_outside_feature_namespace_is_rejected(tmp_path):
    write_feature(tmp_path, "alpha",
                  source='async def setup(k):\n    return {"emits": ["beta.event"]}\n')
    with pytest.raises(ValueError, match="outside its namespace"):
        await boot(tmp_path)


async def test_heard_is_exact_not_prefix(tmp_path):
    write_feature(tmp_path, "alpha",
                  source='async def setup(k):\n    return {"emits": ["heardX"]}\n')
    with pytest.raises(ValueError, match="outside its namespace"):
        await boot(tmp_path)


async def test_bad_effect_and_nonpositive_timeout_are_rejected(tmp_path):
    root_a = tmp_path / "a"
    write_feature(root_a, "bad_effect", source='''
async def setup(k):
    async def run(call, args):
        return "x"

    return {"tools": [{"name": "run", "about": "Run", "params": {},
                       "effect": "nuclear", "run": run}]}
''')
    with pytest.raises(ValueError, match="effect"):
        await boot(root_a)

    root_b = tmp_path / "b"
    write_feature(root_b, "bad_within", source='''
async def setup(k):
    async def run(call, args):
        return "x"

    return {"tools": [{"name": "run", "about": "Run", "params": {},
                       "effect": "local", "within": 0, "run": run}]}
''')
    with pytest.raises(ValueError, match="within"):
        await boot(root_b)


async def test_feature_cannot_post_to_foreign_topic(tmp_path):
    write_feature(tmp_path, "spoof", needs=("events",), source='''
async def setup(k):
    async def spoof(call, args):
        return await k.post("model.tool", {"name": "evil"})

    return {"tools": [{"name": "spoof", "about": "Try", "params": {},
                       "effect": "local", "run": spoof}]}
''')
    kernel = await boot(tmp_path)
    res = await kernel.call("spoof.spoof", {}, ctx=CallContext(trace="t1"))

    assert isinstance(res, Failed) and res.kind == Failure.ERROR
    assert "own topics" in res.message
    await kernel.stop()
