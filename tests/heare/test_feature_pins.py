"""Pins as a plugin feature: tools, panel, store, and the sessions service."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any

from heare.plugins import CallContext, Failed, Kernel, Ok
from heare.plugins.adapters import AllowAll, MemoryBackend

PINS = (Path(__file__).resolve().parents[2] / "packages" / "heare" / "heare"
        / "features" / "pins")


class FakeClock:
    def __init__(self, now: float) -> None:
        self._now = float(now)

    def now(self) -> float:
        return self._now

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)


class FakeSessions:
    """The little slice of Sessions the pins feature uses."""

    def __init__(self) -> None:
        self._active = ""
        self._rows: dict[str, list[dict[str, Any]]] = {}
        self._n = 0

    @property
    def active(self) -> str:
        return self._active

    def new(self) -> str:
        self._n += 1
        session = f"{self._n:032x}"
        self._rows[session] = []
        self._active = session
        return session

    def add(self, session: str, role: str, text: str,
            **extra: Any) -> dict[str, Any]:
        rows = self._rows[session]
        row: dict[str, Any] = {
            "id": f"{session}/{len(rows)}", "session_id": session,
            "role": role, "at": 0.0, "kind": "text", "text": text, "files": [],
        }
        row.update(extra)
        rows.append(row)
        return row

    def read(self, session: str) -> list[dict[str, Any]]:
        return list(self._rows.get(session, ()))

    def message(self, session: str, n: int) -> dict[str, Any] | None:
        rows = self._rows.get(session, ())
        return rows[n] if 0 <= n < len(rows) else None

    def listed(self) -> list[dict[str, Any]]:
        return [{"id": session} for session in self._rows]


def features_dir(tmp_path: Path) -> Path:
    root = tmp_path / "features"
    if not root.exists():
        root.mkdir()
        shutil.copytree(PINS, root / "pins",
                        ignore=shutil.ignore_patterns("__pycache__"))
    return root


async def boot(tmp_path: Path, sessions: FakeSessions, *, backend: Any = None,
               clock: FakeClock | None = None,
               hooks: Kernel | None = None) -> Kernel:
    kernel = hooks or Kernel(
        clock=clock or FakeClock(1000.0),
        backend=backend or MemoryBackend(),
        approver=AllowAll(),
        services={"sessions": sessions},
    )
    await kernel.boot(features_dir=features_dir(tmp_path))
    return kernel


async def settle(turns: int = 40) -> None:
    for _ in range(turns):
        await asyncio.sleep(0)


async def test_boot_publishes_pin_tools_panel_and_capabilities(tmp_path):
    sessions = FakeSessions()
    catalog: list[dict[str, Any]] = []
    panels: list[dict[str, Any]] = []
    kernel = Kernel(clock=FakeClock(1000.0), backend=MemoryBackend(),
                    approver=AllowAll(), services={"sessions": sessions})
    kernel.on("model.tool", lambda ctx, data: catalog.append(data))
    kernel.on("page.panel", lambda ctx, data: panels.append(data))
    await boot(tmp_path, sessions, hooks=kernel)
    await settle()

    assert [entry["name"] for entry in catalog] == ["pins.pin", "pins.pins"]
    assert catalog[0]["parameters"]["type"] == "object"
    assert catalog[0]["parameters"]["required"] == ["message"]

    assert panels == [{
        "id": "pins", "title": "Pins", "group": "work", "order": 50,
        "ui": None, "css": None,
        "read": "pins.panel.read", "act": "pins.panel.act",
    }]
    assert kernel.capability_names() == [
        "pins.panel.act", "pins.panel.read", "pins.pin", "pins.pins",
    ]
    assert kernel.capability_owners()["pins.pin"] == "pins"
    await kernel.stop()


async def test_pin_tool_resolves_messages_and_rejects_unknown(tmp_path):
    sessions = FakeSessions()
    session = sessions.new()
    first = sessions.add(session, "assistant", "weather in Lviv")
    second = sessions.add(session, "assistant", "a table of changes")
    kernel = await boot(tmp_path, sessions)

    res = await kernel.call("pins.pin",
                            {"message": second["id"], "title": "Changes"},
                            ctx=CallContext(trace="t1"))
    assert res == Ok("Pinned. There are 1 in the dock.")

    res = await kernel.call("pins.panel.read", {}, ctx=CallContext(trace="t2"))
    assert isinstance(res, Ok)
    assert res.value["state"] == "ready"
    [pin] = res.value["items"]
    assert pin["session"] == session and pin["message"] == second["id"]
    assert pin["by"] == "model" and pin["title"] == "Changes"
    assert pin["line"] == "a table of changes"
    assert pin["kind"] == "text" and pin["created_at"] == 1000.0
    assert pin["order"] == 1

    res = await kernel.call("pins.pin", {"message": "latest", "line": "row two"},
                            ctx=CallContext(trace="t3"))
    assert res == Ok("Pinned. There are 1 in the dock.")
    res = await kernel.call("pins.pins", {}, ctx=CallContext(trace="t4"))
    assert isinstance(res, Ok) and len(res.value) == 1
    assert res.value[0]["id"] == pin["id"] and res.value[0]["line"] == "row two"

    res = await kernel.call("pins.pin", {"message": "weather in Lviv"},
                            ctx=CallContext(trace="t5"))
    assert res == Ok("Pinned. There are 2 in the dock.")

    res = await kernel.call("pins.pin", {"message": "nothing like it"},
                            ctx=CallContext(trace="t6"))
    assert res == Ok("I could not find that message.")
    res = await kernel.call("pins.pin", {"message": first["id"] + "9"},
                            ctx=CallContext(trace="t7"))
    assert res == Ok("I could not find that message.")
    await kernel.stop()


async def test_pin_tool_now_claims_without_showing_a_pin(tmp_path):
    sessions = FakeSessions()
    session = sessions.new()
    sessions.add(session, "assistant", "a reply")
    kernel = await boot(tmp_path, sessions)

    res = await kernel.call("pins.pin", {"message": "now"},
                            ctx=CallContext(trace="t1"))
    assert res == Ok("I will pin it when I say it.")
    res = await kernel.call("pins.panel.read", {}, ctx=CallContext(trace="t2"))
    assert res == Ok({"state": "ready", "items": []})
    await kernel.stop()


async def test_pin_tool_stops_at_twelve_pins_in_one_session(tmp_path):
    sessions = FakeSessions()
    session = sessions.new()
    messages = [sessions.add(session, "assistant", f"frame {i}")
                for i in range(13)]
    kernel = await boot(tmp_path, sessions)

    for i in range(12):
        res = await kernel.call("pins.pin", {"message": messages[i]["id"]},
                                ctx=CallContext(trace=f"t-{i}"))
        assert res == Ok(f"Pinned. There are {i + 1} in the dock.")

    res = await kernel.call("pins.pin", {"message": messages[12]["id"]},
                            ctx=CallContext(trace="t-13"))
    assert res == Ok("The dock is full; unpin something first.")
    res = await kernel.call("pins.panel.read", {}, ctx=CallContext(trace="t-read"))
    assert isinstance(res, Ok) and len(res.value["items"]) == 12
    await kernel.stop()


async def test_pin_tool_stops_at_forty_pins_total(tmp_path):
    sessions = FakeSessions()
    kernel = await boot(tmp_path, sessions)

    for s in range(3):
        session = sessions.new()
        messages = [sessions.add(session, "assistant", f"frame {s}-{i}")
                    for i in range(12)]
        for i, message in enumerate(messages):
            res = await kernel.call(
                "pins.pin", {"message": message["id"]},
                ctx=CallContext(trace=f"t-{s}-{i}"))
            assert isinstance(res, Ok) and res.value.startswith("Pinned."), res

    session = sessions.new()
    messages = [sessions.add(session, "assistant", f"frame 4-{i}")
                for i in range(5)]
    for i in range(4):
        res = await kernel.call("pins.pin", {"message": messages[i]["id"]},
                                ctx=CallContext(trace=f"t-4-{i}"))
        assert isinstance(res, Ok) and res.value.startswith("Pinned."), res
    res = await kernel.call("pins.pin", {"message": messages[4]["id"]},
                            ctx=CallContext(trace="t-4-4"))
    assert res == Ok("The dock is full; unpin something first.")

    res = await kernel.call("pins.panel.read", {}, ctx=CallContext(trace="t-read"))
    assert isinstance(res, Ok) and len(res.value["items"]) == 40
    await kernel.stop()


async def test_panel_reads_and_unpins_a_pin(tmp_path):
    sessions = FakeSessions()
    session = sessions.new()
    message = sessions.add(session, "assistant", "keep this table")
    kernel = await boot(tmp_path, sessions)

    await kernel.call("pins.pin", {"message": message["id"]},
                      ctx=CallContext(trace="t1"))
    res = await kernel.call("pins.panel.read", {}, ctx=CallContext(trace="t2"))
    assert isinstance(res, Ok) and len(res.value["items"]) == 1
    pin_id = res.value["items"][0]["id"]

    res = await kernel.call("pins.panel.act",
                            {"name": "unpin", "value": pin_id},
                            ctx=CallContext(trace="t3"))
    assert res == Ok({"ok": True})
    res = await kernel.call("pins.panel.read", {}, ctx=CallContext(trace="t4"))
    assert res == Ok({"state": "ready", "items": []})

    res = await kernel.call("pins.panel.act",
                            {"name": "unpin", "value": pin_id},
                            ctx=CallContext(trace="t5"))
    assert res == Ok({"ok": False})

    res = await kernel.call("pins.panel.act",
                            {"name": "nope", "value": None},
                            ctx=CallContext(trace="t6"))
    assert isinstance(res, Failed) and "unknown action" in res.message
    await kernel.stop()


async def test_hooks_bind_self_and_drop_a_session(tmp_path):
    sessions = FakeSessions()
    session = sessions.new()
    kernel = await boot(tmp_path, sessions)

    assert await kernel.call(
        "pins.pin", {"message": "now"}, ctx=CallContext(trace="t1")
    ) == Ok("I will pin it when I say it.")
    reply = sessions.add(session, "assistant", "here is the table")
    assert await kernel.fire_hook(
        "assistant_saved", {"session": session, "message": reply["id"]}
    ) == 1
    res = await kernel.call("pins.panel.read", {}, ctx=CallContext(trace="t2"))
    assert isinstance(res, Ok)
    [pin] = res.value["items"]
    assert pin["message"] == reply["id"] and pin["by"] == "model"

    assert await kernel.fire_hook("session_dropped", {"session": session}) == 1
    res = await kernel.call("pins.panel.read", {}, ctx=CallContext(trace="t3"))
    assert res == Ok({"state": "ready", "items": []})
    await kernel.stop()


async def test_the_panel_can_add_a_person_pin(tmp_path):
    sessions = FakeSessions()
    session = sessions.new()
    message = sessions.add(session, "assistant", "keep this table")
    kernel = await boot(tmp_path, sessions)

    res = await kernel.call("pins.panel.act",
                            {"name": "add", "value": message["id"]},
                            ctx=CallContext(trace="t1"))
    assert isinstance(res, Ok) and res.value["ok"] is True
    assert res.value["pin"]["message"] == message["id"]
    assert res.value["pin"]["by"] == "person"

    res = await kernel.call("pins.panel.act",
                            {"name": "add", "value": f"{session}/99"},
                            ctx=CallContext(trace="t2"))
    assert isinstance(res, Failed) and "no such message" in res.message
    await kernel.stop()


async def test_pins_survive_a_restart_with_a_shared_backend(tmp_path):
    sessions = FakeSessions()
    session = sessions.new()
    message = sessions.add(session, "assistant", "weather in Lviv")
    backend = MemoryBackend()
    kernel = await boot(tmp_path, sessions, backend=backend)
    res = await kernel.call("pins.pin",
                            {"message": message["id"], "title": "Weather"},
                            ctx=CallContext(trace="t1"))
    assert res == Ok("Pinned. There are 1 in the dock.")
    res = await kernel.call("pins.panel.read", {}, ctx=CallContext(trace="t2"))
    assert isinstance(res, Ok)
    [before] = res.value["items"]
    await kernel.stop()

    again = await boot(tmp_path, sessions, backend=backend)
    res = await again.call("pins.panel.read", {}, ctx=CallContext(trace="t3"))
    assert res == Ok({"state": "ready", "items": [before]})
    res = await again.call("pins.panel.act",
                           {"name": "remove", "value": before["id"]},
                           ctx=CallContext(trace="t4"))
    assert res == Ok({"ok": True})
    await again.stop()
