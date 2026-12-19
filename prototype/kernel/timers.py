"""Persistent timers: rows in a schedule, re-armed after a restart."""

from __future__ import annotations

import asyncio
from typing import Any

from .context import CallContext

_SCHEDULE_KEY = "__schedule__"


class Timers:
    def __init__(self, kernel: Any) -> None:
        self._kernel = kernel
        self._ids = 0
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._stopped = False

    def _rows(self) -> list[dict]:
        data = self._kernel.backend.load(_SCHEDULE_KEY)
        rows = data.get("rows")
        return list(rows) if isinstance(rows, list) else []

    def _save(self, rows: list[dict]) -> None:
        self._kernel.backend.save(_SCHEDULE_KEY, {"rows": rows})

    def at(self, due: float, topic: str, data: Any, *, owner: str, trace: str) -> str:
        self._ids += 1
        row = {
            "id": f"timer-{self._ids}",
            "owner": owner,
            "due": float(due),
            "topic": topic,
            "data": data,
            "trace": trace,
        }
        rows = self._rows()
        rows.append(row)
        self._save(rows)
        self._wake.set()
        return row["id"]

    def pending(self, owner: str | None = None) -> list[dict]:
        return [r for r in self._rows() if owner is None or r["owner"] == owner]

    def rearm(self) -> None:
        if self._task is None or self._task.done():
            self._stopped = False
            self._task = asyncio.create_task(self._loop())

    async def _wait(self, delay: float) -> bool:
        """True when the delay elapsed; False when a new timer woke us early."""
        sleeper = asyncio.create_task(self._kernel.clock.sleep(delay))
        waker = asyncio.create_task(self._wake.wait())
        done, pending = await asyncio.wait({sleeper, waker}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._wake.clear()
        return sleeper in done

    async def _loop(self) -> None:
        while not self._stopped:
            rows = sorted(self._rows(), key=lambda r: r["due"])
            if not rows:
                await self._wake.wait()
                self._wake.clear()
                continue
            delay = max(0.0, float(rows[0]["due"]) - self._kernel.clock.now())
            if delay > 0 and not await self._wait(delay):
                continue
            now = self._kernel.clock.now()
            rows = self._rows()
            due = sorted((r for r in rows if r["due"] <= now), key=lambda r: r["due"])
            if not due:
                continue
            rest = [r for r in rows if r["due"] > now]
            self._save(rest)  # marked before firing: at-most-once
            for row in due:
                ctx = CallContext(trace=row["trace"], feature=row["owner"])
                await self._kernel.bus.post(row["topic"], row["data"], ctx=ctx)

    async def stop(self) -> None:
        self._stopped = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
