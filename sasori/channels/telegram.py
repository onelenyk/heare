"""Compact Telegram long-polling pocket bridge wired directly into SasoriCore."""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.request
from collections.abc import Callable

from sasori.core.loop import PerceivedInput, SasoriCore

logger = logging.getLogger("sasori.channels.telegram")

TransportFn = Callable[[str, dict[str, object]], dict[str, object]]


def _default_telegram_transport(token: str) -> TransportFn:
    base = f"https://api.telegram.org/bot{token}"

    def call(method: str, payload: dict[str, object]) -> dict[str, object]:
        req = urllib.request.Request(
            f"{base}/{method}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        return raw if isinstance(raw, dict) else {}

    return call


class TelegramBridge:
    """Allowlist-guarded Telegram Bot bridge feeding messages into SasoriCore."""

    def __init__(
        self,
        *,
        token: str,
        allowed_user_id: int,
        core: SasoriCore,
        transport: TransportFn | None = None,
    ) -> None:
        self.token = token
        self.allowed_user_id = allowed_user_id
        self.core = core
        self.transport: TransportFn = transport or _default_telegram_transport(token)

    async def process_update(self, update: dict[str, object]) -> str | None:
        """Process one Telegram update if from allowlisted user; return sent reply or None."""
        msg = update.get("message")
        if not isinstance(msg, dict):
            return None

        sender = msg.get("from")
        chat = msg.get("chat")
        if not isinstance(sender, dict) or not isinstance(chat, dict):
            return None

        user_id = sender.get("id")
        chat_id = chat.get("id")
        if user_id != self.allowed_user_id:
            logger.warning("Ignoring Telegram message from unauthorized user_id=%r", user_id)
            return None

        text = str(msg.get("text") or "").strip()
        if not text:
            return None

        update_id = update.get("update_id", "0")
        decision = await self.core.handle_perceived(
            PerceivedInput(
                episode_id=f"tg-{update_id}",
                text=text,
                person=True,
                addressed=True,
            )
        )
        if decision.mode == "reply" and decision.reply:
            self.transport("sendMessage", {"chat_id": chat_id, "text": decision.reply})
            return decision.reply
        return None

    async def poll_once(self, offset: int | None = None, timeout_s: int = 20) -> int | None:
        """Fetch and handle one batch of Telegram updates, returning next offset."""
        payload: dict[str, object] = {"timeout": timeout_s}
        if offset is not None:
            payload["offset"] = offset
        resp = await asyncio.to_thread(self.transport, "getUpdates", payload)
        updates = resp.get("result")
        if not isinstance(updates, list):
            return offset

        next_offset = offset
        for upd in updates:
            if not isinstance(upd, dict):
                continue
            uid = upd.get("update_id")
            if isinstance(uid, int):
                next_offset = uid + 1
            await self.process_update(upd)
        return next_offset

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        offset: int | None = None
        while stop_event is None or not stop_event.is_set():
            try:
                offset = await self.poll_once(offset=offset, timeout_s=20)
            except (OSError, TimeoutError, ValueError) as exc:
                logger.warning("Telegram poll error: %s", exc)
                await asyncio.sleep(2.0)
