"""The event bus: fire-and-forget posts plus request/response calls."""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass, replace
from typing import Any, Callable

from .context import CallContext, CallResult, Failed, Failure

Handler = Callable[[CallContext, Any], Any]


@dataclass(frozen=True)
class _Item:
    topic: str
    data: Any
    ctx: CallContext
    handler: Handler


class Bus:
    def __init__(self, kernel: Any) -> None:
        self._kernel = kernel
        self._subs: dict[str, list[tuple[str, Handler]]] = {}
        self._queues: dict[str, asyncio.Queue[_Item]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._open = False
        self.unmatched: list[tuple[str, str]] = []

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self) -> None:
        self._open = True

    def topics(self) -> set[str]:
        return set(self._subs)

    def on(self, owner: str, topic: str, handler: Handler) -> Callable[[], None]:
        if not topic:
            raise ValueError("topic must not be empty")
        entry = (owner, handler)
        self._subs.setdefault(topic, []).append(entry)
        self._ensure_mailbox(owner)

        def dispose() -> None:
            current = self._subs.get(topic)
            if not current:
                return
            try:
                current.remove(entry)
            except ValueError:
                return
            if not current:
                self._subs.pop(topic, None)

        return dispose

    def _ensure_mailbox(self, owner: str) -> asyncio.Queue[_Item]:
        queue = self._queues.get(owner)
        if queue is not None:
            return queue
        queue = asyncio.Queue()
        self._queues[owner] = queue
        task = asyncio.create_task(self._drain(owner, queue))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return queue

    async def _drain(self, owner: str, queue: asyncio.Queue[_Item]) -> None:
        while True:
            item = await queue.get()
            try:
                result = item.handler(item.ctx, item.data)
                if inspect.isawaitable(result):
                    await result
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._kernel.mark_trouble(owner, exc)

    def publish(self, topic: str, data: Any) -> int:
        """Fan-out for declarations (catalogues, panels); no caller context."""
        subs = list(self._subs.get(topic, []))
        for owner, handler in subs:
            ctx = CallContext(trace=self._kernel.new_trace(), feature=owner)
            self._ensure_mailbox(owner).put_nowait(_Item(topic, data, ctx, handler))
        return len(subs)

    async def post(self, topic: str, data: Any, *, ctx: CallContext) -> int:
        if not self._open:
            raise RuntimeError("the kernel is not ready")
        subs = list(self._subs.get(topic, []))
        if not subs:
            self.unmatched.append((topic, ctx.trace))
        for owner, handler in subs:
            child = replace(ctx, feature=owner)
            self._ensure_mailbox(owner).put_nowait(_Item(topic, data, child, handler))
        return len(subs)

    async def call(self, target: str, args: Any, *, ctx: CallContext) -> CallResult:
        cap = self._kernel.caps.get(target)
        if cap is None:
            return Failed(Failure.UNAVAILABLE, target)
        if self._kernel.gate.required(cap.effect):
            allowed = await self._kernel.gate.allow(cap.name, cap.owner, cap.effect, args, ctx)
            if not allowed:
                return Failed(Failure.DENIED, target)
        payload = args if isinstance(args, dict) else {}
        return await self._kernel.caps.invoke(cap, payload, replace(ctx, feature=cap.owner))

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        self._queues.clear()
