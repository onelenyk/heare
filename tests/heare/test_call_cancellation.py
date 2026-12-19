"""Call cancellation: the brain gives up, the message reaches the hands."""

from __future__ import annotations

import asyncio
import json
import os

import pytest

from heare import native_hands
from heare.api import skills
from heare.config import Settings
from tests.heare.test_api import _close, _knock, _open

SLOW = {"name": "slow", "about": "Чекає", "effect": "harmless",
        "params": {"type": "object", "properties": {}}}


async def _until(predicate, timeout: float = 2.0) -> None:
    end = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("condition was not reached")
        await asyncio.sleep(0.005)


async def _stream_events(response, want: int, timeout: float = 2.0) -> list[dict]:
    got: list[dict] = []
    end = asyncio.get_running_loop().time() + timeout
    while len(got) < want:
        left = end - asyncio.get_running_loop().time()
        if left <= 0:
            raise AssertionError(f"only got {len(got)} events: {got}")
        chunk = await asyncio.wait_for(response.content.readany(), left)
        for line in chunk.decode().splitlines():
            if not line.startswith("data: "):
                continue
            payload = json.loads(line[6:])
            if payload.get("kind") != "tick":
                got.append(payload)
    return got


async def test_a_timed_out_call_emits_call_cancel(tmp_path, monkeypatch):
    (tmp_path / "parts.json").write_text(
        '["native@desk", "oled@desk"]', encoding="utf-8")
    monkeypatch.setattr(skills, "CALL_S", 0.05)
    room, client, master, _ = await _open(tmp_path)
    panel = await _knock(client, master, "oled@desk", ["output"], skills=[SLOW])
    hand = await _knock(client, master, "native@desk", ["executor"])
    events = room.core.state.subscribe()
    stream = await client.get("/api/events", headers=panel)

    answer = await client.post("/api/skills/call", json={
        "part": "oled@desk", "name": "slow", "args": {}}, headers=hand)
    assert await answer.json() == {
        "ok": False, "result": "the part did not answer"}

    seen = []
    while not events.empty():
        seen.append(events.get_nowait())
    call = next(event for event in seen if event.kind == "call")
    cancels = [event for event in seen if event.kind == "call_cancel"]
    assert len(cancels) == 1
    assert cancels[0].data == {"part": "oled@desk", "id": call.data["id"]}

    # A part's stream only keeps events of its channel, so the cancel must
    # carry one to reach the hands through part.follow.
    payloads = await _stream_events(stream, 2)
    stream.close()
    wire_call = next(p for p in payloads if p["kind"] == "call")
    wire_cancel = next(p for p in payloads if p["kind"] == "call_cancel")
    assert wire_cancel["id"] == wire_call["id"]
    assert wire_cancel["part"] == "oled@desk"
    assert wire_cancel["channel"] == "oled"
    await _close(room, client)


async def test_a_cancelled_wait_emits_call_cancel(tmp_path, monkeypatch):
    (tmp_path / "parts.json").write_text('["oled@desk"]', encoding="utf-8")
    made = []
    real_calls = skills.Calls

    class RecordingCalls(real_calls):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            made.append(self)

    monkeypatch.setattr(skills, "Calls", RecordingCalls)
    room, client, master, _ = await _open(tmp_path)
    calls = made[-1]
    events = room.core.state.subscribe()
    call_id, waiting = calls.open("oled@desk")
    task = asyncio.create_task(calls.wait(call_id, waiting, 60))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    cancel = None
    while cancel is None:
        event = await asyncio.wait_for(events.get(), 2)
        if event.kind == "call_cancel":
            cancel = event
    assert cancel.data == {"part": "oled@desk", "id": call_id}
    await _close(room, client)


async def test_the_hands_cancel_the_task_for_that_call(tmp_path, monkeypatch):
    started: list[str] = []
    cancelled: list[str] = []
    posted: list[tuple[str, dict]] = []

    async def skill(args: dict, name: str, wire=None):
        tag = args["tag"]
        started.append(tag)
        if tag == "ok":
            return True, "ok result"
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(tag)
            if tag == "stubborn":
                return True, "finished anyway"
            raise
        return True, "unreachable"

    class FakeWire:
        def __init__(self) -> None:
            self.ready = asyncio.Event()

        def report(self, values=None) -> None:
            if values and "waiting" in str(values.get("work") or ""):
                self.ready.set()

        async def post(self, path: str, body=None, timeout=None):
            posted.append((path, body))

    async def fake_live(about, work, *, on_event=None, **kwargs):
        wire = FakeWire()
        job = asyncio.create_task(work(wire))
        try:
            await asyncio.wait_for(wire.ready.wait(), 2)
            on_event({"kind": "call", "id": 10, "name": "slow",
                      "args": {"tag": "a"}})
            on_event({"kind": "call", "id": 11, "name": "slow",
                      "args": {"tag": "b"}})
            on_event({"kind": "call", "id": 12, "name": "slow",
                      "args": {"tag": "stubborn"}})
            on_event({"kind": "call", "id": 13, "name": "slow",
                      "args": {"tag": "ok"}})
            await _until(lambda: len(started) == 4)

            on_event({"kind": "call_cancel", "id": 999})
            await asyncio.sleep(0.02)
            assert cancelled == []

            for call_id in (10, 11, 12):
                on_event({"kind": "call_cancel", "id": call_id})
            await _until(lambda: sorted(cancelled) == ["a", "b", "stubborn"])
            await _until(lambda: len(posted) == 1)
            await asyncio.sleep(0.02)
            return 0
        finally:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)

    monkeypatch.setattr(native_hands, "run_direct_skill", skill)
    monkeypatch.setattr(native_hands.part, "live", fake_live)
    settings = Settings(path=tmp_path / "config.toml")
    assert await native_hands.run(settings=settings, host="desk") == 0
    assert posted == [("/api/skills/13", {"ok": True, "result": "ok result"})]


async def test_cancelling_a_shell_call_kills_its_command(tmp_path):
    pid_file = tmp_path / "pid"
    command = f"echo $$ > '{pid_file}'; sleep 30"
    task = asyncio.create_task(native_hands._shell(command, tmp_path, 60))
    await _until(pid_file.exists)
    pid = int(pid_file.read_text())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        pass
    else:
        raise AssertionError(f"shell process {pid} survived cancellation")
