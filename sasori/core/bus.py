"""Two-lane EventBus: guaranteed bounded control lane + drop-oldest telemetry ring."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Event:
    """One event circulating inside the Core EventBus."""

    kind: str
    payload: dict[str, object]
    ts: float = field(default_factory=time.time)


class EventBus:
    """Separates reliable control events from lossy proprioception/UI telemetry."""

    def __init__(self) -> None:
        self._control_subs: list[asyncio.Queue[Event]] = []
        self._telemetry_subs: list[asyncio.Queue[Event]] = []

    def subscribe_control(self, maxsize: int = 256) -> asyncio.Queue[Event]:
        q: asyncio.Queue[Event] = asyncio.Queue(maxsize=maxsize)
        self._control_subs.append(q)
        return q

    def unsubscribe_control(self, q: asyncio.Queue[Event]) -> None:
        if q in self._control_subs:
            self._control_subs.remove(q)

    def subscribe_telemetry(self, maxsize: int = 64) -> asyncio.Queue[Event]:
        q: asyncio.Queue[Event] = asyncio.Queue(maxsize=maxsize)
        self._telemetry_subs.append(q)
        return q

    def unsubscribe_telemetry(self, q: asyncio.Queue[Event]) -> None:
        if q in self._telemetry_subs:
            self._telemetry_subs.remove(q)

    async def publish_control(self, event: Event) -> None:
        """Deliver control events reliably without blocking on telemetry consumers."""
        for q in list(self._control_subs):
            await q.put(event)

    def publish_telemetry(self, event: Event) -> int:
        """Deliver telemetry with drop-oldest semantics so slow readers never stall."""
        dropped = 0
        for q in list(self._telemetry_subs):
            if q.full():
                try:
                    q.get_nowait()
                    dropped += 1
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                dropped += 1
        return dropped
