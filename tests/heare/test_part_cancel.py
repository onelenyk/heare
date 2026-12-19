"""Cancellation at the part: a brain cancel reaches the work for that call."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from heare import part
from heare.config import Settings


async def _until(predicate, timeout: float = 2.0) -> None:
    end = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("condition was not reached")
        await asyncio.sleep(0.005)


class _Brain:
    """A small brain: approves the knock and serves a controlled SSE stream."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[str | None] = asyncio.Queue()
        self.streams = 0
        self.knocks = 0

    async def bodies(self, request: web.Request) -> web.Response:
        self.knocks += 1
        return web.json_response({"approved": True, "pid": "eyes@mac"})

    async def input(self, request: web.Request) -> web.Response:
        await request.read()
        return web.json_response({"ok": True})

    async def stream(self, request: web.Request) -> web.StreamResponse:
        self.streams += 1
        response = web.StreamResponse(
            headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(b": opened\n\n")
        try:
            while True:
                item = await self.queue.get()
                if item is None:
                    break
                await response.write(f"data: {item}\n\n".encode())
        except ConnectionResetError:
            pass
        finally:
            try:
                await response.write_eof()
            except Exception:  # noqa: BLE001 — the client may already be gone
                pass
        return response

    def send(self, payload: dict) -> None:
        self.queue.put_nowait(json.dumps(payload))

    def close_stream(self) -> None:
        self.queue.put_nowait(None)


@asynccontextmanager
async def _brain(tmp_path, monkeypatch):
    brain = _Brain()
    app = web.Application()
    app.router.add_post("/api/bodies", brain.bodies)
    app.router.add_post("/api/input", brain.input)
    app.router.add_get("/api/events", brain.stream)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setattr(part, "RETRY_S", 0.02)
    token = tmp_path / "token"
    token.write_text("master", encoding="utf-8")
    settings = Settings(
        path=tmp_path / "config.toml", api_token_file=token,
        machine_token_file=tmp_path / "machine",
        url=str(server.make_url("")).rstrip("/"))
    try:
        yield brain, settings
    finally:
        for _ in range(4):
            brain.queue.put_nowait(None)
        await server.close()


async def test_cancels_stop_registered_tasks_and_callbacks_once():
    cancels = part.Cancels()
    stopped: list[str] = []

    async def waiting() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append("task")
            raise

    task = asyncio.create_task(waiting())
    await asyncio.sleep(0)
    cancels.add(10, task)
    cancels.add(10, lambda: stopped.append("callback"))

    def fails() -> None:
        raise RuntimeError("this callback cannot stop the next one")

    cancels.add(10, fails)
    cancels.add(10, lambda: stopped.append("after"))

    assert len(cancels) == 4 and 10 in cancels
    assert cancels.cancel(10) is True
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()
    assert set(stopped) == {"task", "callback", "after"}
    assert len(cancels) == 0 and 10 not in cancels
    # Cancelled entries do not leak: a second cancel is unknown, not a repeat.
    assert cancels.cancel(10) is False
    assert set(stopped) == {"task", "callback", "after"}


async def test_finished_tasks_leave_and_unknown_cancels_are_ignored():
    cancels = part.Cancels()
    ran: list[int] = []

    async def quick() -> None:
        await asyncio.sleep(0)

    task = asyncio.create_task(quick())
    cancels.add(1, task)
    await task
    await asyncio.sleep(0)
    assert len(cancels) == 0 and 1 not in cancels

    # A task already finished is not kept either.
    cancels.add(2, task)
    assert len(cancels) == 0

    cancels.add(3, lambda: ran.append(3))
    assert cancels.cancel(999) is False
    assert ran == []
    cancels.forget(3)
    assert len(cancels) == 0
    assert cancels.cancel(3) is False
    assert ran == []


async def test_close_cancels_everything_and_waits_for_tasks():
    cancels = part.Cancels()
    stopped: list[str] = []

    async def slow_stop() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0.01)
            stopped.append("finished")
            raise

    task = asyncio.create_task(slow_stop())
    await asyncio.sleep(0)
    cancels.add(5, task)
    cancels.add(6, lambda: stopped.append("callback"))

    await cancels.close()

    assert task.cancelled()
    assert set(stopped) == {"finished", "callback"}
    assert len(cancels) == 0
    assert cancels.cancel(5) is False


async def test_call_cancel_events_from_the_stream_stop_work_by_id(
        tmp_path, monkeypatch):
    seen: list[dict] = []
    stopped: list[str] = []
    held: list[asyncio.Task] = []
    ready = asyncio.Event()

    async def wait_forever() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append("task")
            raise

    async def work(wire: part.Wire) -> int:
        task = asyncio.create_task(wait_forever())
        await asyncio.sleep(0)
        held.append(task)
        wire.cancels.add(10, task)
        wire.cancels.add(11, lambda: stopped.append("callback"))
        wire.cancels.add(12, lambda: stopped.append("legacy"))
        ready.set()
        await asyncio.Event().wait()
        return 0

    async with _brain(tmp_path, monkeypatch) as (brain, settings):
        running = asyncio.create_task(part.live(
            {"channel": "eyes", "key": "eyes@mac"}, work,
            settings=settings, on_event=seen.append))
        try:
            await asyncio.wait_for(ready.wait(), 2)
            await _until(lambda: brain.streams >= 1)
            brain.send({"kind": "said", "channel": "eyes", "text": "ready"})
            await _until(
                lambda: any(e.get("text") == "ready" for e in seen))

            # Unknown and malformed ids change nothing, and the stream lives.
            brain.send({"kind": "call_cancel", "id": 999})
            brain.send({"kind": "call_cancel"})
            brain.send({"kind": "said", "channel": "eyes", "text": "unknown"})
            await _until(
                lambda: any(e.get("text") == "unknown" for e in seen))
            assert stopped == [] and not held[0].done()

            # No channel (an older brain), an alternate field spelling, and
            # today's explicit channel all reach the registered work.
            brain.send({"kind": "call_cancel", "id": 10})
            brain.send({"kind": "call_cancel", "call_id": 11})
            brain.send({"kind": "call_cancel", "id": 12, "channel": "eyes"})
            await _until(
                lambda: sorted(stopped) == ["callback", "legacy", "task"])
            await _until(held[0].cancelled)

            # A repeated cancel for a call already gone does nothing.
            brain.send({"kind": "call_cancel", "id": 11})
            brain.send({"kind": "said", "channel": "eyes", "text": "done"})
            await _until(
                lambda: any(e.get("text") == "done" for e in seen))
            assert stopped.count("callback") == 1
            # Existing on_event workers still see the raw cancel events.
            assert any(e.get("kind") == "call_cancel" for e in seen)
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)


async def test_a_stream_reconnect_cancels_and_forgets_the_old_calls(
        tmp_path, monkeypatch):
    seen: list[dict] = []
    stopped: list[str] = []
    held: list[asyncio.Task] = []
    wires: list[part.Wire] = []
    ready = asyncio.Event()

    async def wait_forever() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append("task")
            raise

    async def work(wire: part.Wire) -> int:
        wires.append(wire)
        task = asyncio.create_task(wait_forever())
        await asyncio.sleep(0)
        held.append(task)
        wire.cancels.add(1, task)
        wire.cancels.add(2, lambda: stopped.append("callback"))
        ready.set()
        await asyncio.Event().wait()
        return 0

    async with _brain(tmp_path, monkeypatch) as (brain, settings):
        running = asyncio.create_task(part.live(
            {"channel": "eyes", "key": "eyes@mac"}, work,
            settings=settings, on_event=seen.append))
        try:
            await asyncio.wait_for(ready.wait(), 2)
            await _until(lambda: brain.streams >= 1)
            brain.send({"kind": "said", "channel": "eyes", "text": "first"})
            await _until(
                lambda: any(e.get("text") == "first" for e in seen))
            wire = wires[0]
            assert len(wire.cancels) == 2

            brain.close_stream()
            await _until(lambda: brain.streams >= 2 and brain.knocks >= 2)
            await _until(
                lambda: sorted(stopped) == ["callback", "task"])
            await _until(held[0].cancelled)
            assert len(wire.cancels) == 0
            assert 1 not in wire.cancels and 2 not in wire.cancels

            # The reconnected stream still delivers cancellations.
            brain.send({"kind": "said", "channel": "eyes", "text": "again"})
            await _until(
                lambda: any(e.get("text") == "again" for e in seen))
            wire.cancels.add(3, lambda: stopped.append("after"))
            brain.send({"kind": "call_cancel", "id": 3})
            await _until(lambda: "after" in stopped)
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)


async def test_part_exit_cancels_registered_work_and_cleans_up(
        tmp_path, monkeypatch):
    stopped: list[str] = []
    held: list[asyncio.Task] = []
    wires: list[part.Wire] = []

    async def slow_stop(tag: str) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0.01)
            stopped.append(tag)
            raise

    async def work(wire: part.Wire) -> int:
        wires.append(wire)
        one = asyncio.create_task(slow_stop("task"))
        other = asyncio.create_task(slow_stop("other"))
        await asyncio.sleep(0)
        held.extend([one, other])
        wire.cancels.add(20, one)
        wire.cancels.add(20, lambda: stopped.append("callback"))
        wire.cancels.add(21, other)
        return 6

    async with _brain(tmp_path, monkeypatch) as (_brain_state, settings):
        code = await asyncio.wait_for(part.live(
            {"channel": "eyes", "key": "eyes@mac"}, work,
            settings=settings), 2)

    assert code == 6
    assert sorted(stopped) == ["callback", "other", "task"]
    assert all(task.cancelled() for task in held)
    assert len(wires[0].cancels) == 0
