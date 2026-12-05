"""Shared gateway bridge between ``heare.part.Wire`` and messaging adapters."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from heare.core.i18n import _

logger = logging.getLogger("heare.gateway")


def split_message(text: str, limit: int = 4096) -> list[str]:
    """Split long replies at paragraph, newline, or word boundaries."""
    clean = (text or "").strip()
    if not clean:
        return []
    if len(clean) <= limit:
        return [clean]

    chunks: list[str] = []
    remaining = clean
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = -1
        for sep in ("\n\n", "\n", " "):
            idx = window.rfind(sep)
            if idx >= limit // 3:
                cut = idx + len(sep)
                break
        if cut <= 0:
            cut = limit
        part_text = remaining[:cut].rstrip()
        if part_text:
            chunks.append(part_text)
        remaining = remaining[cut:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


class GatewayAdapter(Protocol):
    """Platform-specific messaging adapter driven by ``BrainBridge``."""

    channel: str

    def active_chat_id(self) -> int | str | None: ...

    async def send_text(self, chat_id: int | str, text: str) -> None: ...

    async def send_typing(self, chat_id: int | str) -> None: ...

    async def send_status(self, chat_id: int | str, verb: str) -> None: ...

    async def send_permission(
        self, chat_id: int | str, perm_id: int, what: str, reason: str = ""
    ) -> None: ...

    async def send_question(
        self, chat_id: int | str, question_id: int, what: str
    ) -> None: ...


class BrainBridge:
    """Routes brain SSE events to a ``GatewayAdapter`` and forwards inputs back."""

    def __init__(self, adapter: GatewayAdapter) -> None:
        self.adapter = adapter
        self.wire: Any = None
        self.brain_name: str = "heare"
        self.enabled: bool = True
        self._tasks: set[asyncio.Task[None]] = set()

    def attach(self, wire: Any) -> None:
        self.wire = wire
        if wire.name:
            self.brain_name = wire.name

    def _spawn(self, coro: Awaitable[None]) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._on_task_done)

    def _on_task_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.warning("gateway event delivery failed: %s", exc)

    def on_event(self, event: dict) -> None:
        """Handle a single SSE event from ``part.live`` (synchronous callback)."""
        kind = str(event.get("kind") or "")
        if kind == "control" and event.get("channel") == self.adapter.channel:
            if event.get("name") == "enabled":
                self.enabled = bool(event.get("value"))
                if self.wire is not None:
                    self.wire.report({"enabled": self.enabled})
            return

        if not self.enabled:
            return

        chat_id = self.adapter.active_chat_id()
        if chat_id is None:
            return

        if kind == "said" and event.get("text"):
            self._spawn(self.adapter.send_text(chat_id, str(event["text"])))
        elif kind == "verb":
            verb = str(event.get("name") or "").strip()
            if verb:
                self._spawn(self.adapter.send_status(chat_id, verb))
            else:
                self._spawn(self.adapter.send_typing(chat_id))
        elif kind in ("failed", "cannot"):
            why = str(event.get("why") or kind)
            self._spawn(self.adapter.send_text(chat_id, f"({why})"))
        elif kind == "permission" and event.get("id") is not None:
            self._spawn(
                self.adapter.send_permission(
                    chat_id,
                    int(event["id"]),
                    str(event.get("what") or ""),
                    str(event.get("why") or ""),
                )
            )
        elif kind == "question" and event.get("id") is not None:
            self._spawn(
                self.adapter.send_question(
                    chat_id,
                    int(event["id"]),
                    str(event.get("what") or ""),
                )
            )

    async def send_input(self, text: str, *, addressed: bool = True) -> None:
        if self.wire is None:
            return
        await self.wire.post(
            "/api/input",
            {
                "channel": self.adapter.channel,
                "kind": "heard",
                "text": text,
                "addressed": addressed,
            },
        )

    async def stop_work(self) -> bool:
        if self.wire is None:
            return False
        resp = await self.wire.post("/api/stop", {})
        return resp.is_success

    async def answer_permission(self, perm_id: int, allow: bool) -> bool:
        if self.wire is None:
            return False
        resp = await self.wire.post(f"/api/permission/{perm_id}", {"allow": allow})
        return resp.is_success

    async def answer_question(self, question_id: int, answer: str) -> bool:
        if self.wire is None:
            return False
        resp = await self.wire.post(f"/api/answer/{question_id}", {"answer": answer})
        return resp.is_success

    async def list_sessions(self) -> list[dict]:
        if self.wire is None:
            return []
        resp = await self.wire.client.get(f"{self.wire.base}/api/sessions", timeout=10.0)
        if not resp.is_success:
            return []
        data = resp.json()
        return list(data.get("sessions") or []) if isinstance(data, dict) else []

    async def new_session(self) -> str:
        if self.wire is None:
            return ""
        resp = await self.wire.post("/api/sessions", {})
        if not resp.is_success:
            return ""
        data = resp.json()
        return str(data.get("id") or data.get("active") or "")

    async def open_session(self, session_id: str) -> bool:
        if self.wire is None:
            return False
        resp = await self.wire.post(f"/api/sessions/{session_id}/open", {})
        return resp.is_success

    async def status_text(self) -> str:
        if self.wire is None:
            return _("The brain is not connected yet.")
        resp = await self.wire.client.get(f"{self.wire.base}/api/state", timeout=10.0)
        if not resp.is_success:
            return _("Could not read brain state.")
        data = resp.json()
        phase = data.get("phase", "unknown")
        tasks = data.get("tasks") or {}
        running = sum(
            1 for t in tasks.values() if isinstance(t, dict) and t.get("status") == "running"
        )
        return _("Brain: {name} | phase: {phase} | running tasks: {count}").format(
            name=self.brain_name, phase=phase, count=running
        )

    async def settle(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)


EventHandler = Callable[[dict], None]
