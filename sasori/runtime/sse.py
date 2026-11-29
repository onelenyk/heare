"""Server-Sent Events (SSE) hub and TelemetryPort adapter for Sasori runtime."""

from __future__ import annotations

import asyncio
import json
import threading
from collections import defaultdict
from collections.abc import AsyncIterator


class SseHub:
    """Manages per-channel asyncio.Queue subscribers for Server-Sent Events."""

    def __init__(self, *, max_queue_size: int = 256) -> None:
        self._max_queue_size = max_queue_size
        self._lock = threading.Lock()
        self._subscribers: dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]]] = (
            defaultdict(set)
        )

    def publish(self, channel: str, event_type: str, payload: dict[str, object]) -> None:
        """Publish an event to all active subscribers on a channel."""
        safe_event = event_type.replace("\r", "").replace("\n", "")
        data = json.dumps(payload, ensure_ascii=False, default=str)
        frame = f"event: {safe_event}\ndata: {data}\n\n"
        with self._lock:
            targets = list(self._subscribers.get(channel, ()))
        dead: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]] = []
        for entry in targets:
            loop, queue = entry
            if loop.is_closed():
                dead.append(entry)
                continue
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                self._enqueue(queue, frame)
            else:
                try:
                    loop.call_soon_threadsafe(self._enqueue, queue, frame)
                except RuntimeError:
                    dead.append(entry)
                    continue
        if dead:
            with self._lock:
                subs = self._subscribers.get(channel)
                if subs is not None:
                    for entry in dead:
                        subs.discard(entry)
                    if not subs:
                        self._subscribers.pop(channel, None)

    def _enqueue(self, queue: asyncio.Queue[str], frame: str) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(frame)
        except asyncio.QueueFull:
            pass

    async def stream(
        self, channel: str, *, keepalive_seconds: float = 15.0
    ) -> AsyncIterator[str]:
        """Yield SSE frames for a channel, emitting keepalive comments on timeout."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=self._max_queue_size)
        entry = (loop, queue)
        with self._lock:
            self._subscribers[channel].add(entry)
        try:
            yield ": connected\n\n"
            while True:
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=keepalive_seconds)
                    yield frame
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            with self._lock:
                subs = self._subscribers.get(channel)
                if subs is not None:
                    subs.discard(entry)
                    if not subs:
                        self._subscribers.pop(channel, None)


class SseTelemetryAdapter:
    """TelemetryPort implementation that forwards events to an SseHub."""

    def __init__(self, hub: SseHub, *, default_channel: str = "dev") -> None:
        self.hub = hub
        self.default_channel = default_channel

    def emit(self, event_type: str, payload: dict[str, object]) -> None:
        """Emit a structured telemetry event onto the appropriate SSE channel."""
        channel = str(payload.get("channel") or "").strip()
        if not channel:
            thread_id = str(payload.get("thread_id") or "")
            if thread_id.startswith("world:") or event_type.startswith("world."):
                channel = "world"
            else:
                channel = self.default_channel
        self.hub.publish(channel, event_type, payload)
