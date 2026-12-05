"""Telegram Bot API adapter for ``heare-gateway``."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from heare.core.i18n import _
from heare.gateway.base import BrainBridge, split_message

logger = logging.getLogger("heare.gateway.telegram")

_TELEGRAM_LIMIT = 4096
_POLL_TIMEOUT_S = 25


@dataclass(frozen=True)
class TelegramConfig:
    token: str
    allow_from: tuple[int, ...] = ()
    default_chat_id: int | None = None
    state_path: Path | None = None
    api_base: str = "https://api.telegram.org"


class TelegramClient:
    """Thin async Bot API client backed by ``httpx.AsyncClient``."""

    def __init__(
        self,
        token: str,
        *,
        api_base: str = "https://api.telegram.org",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._token = token
        self._base = f"{api_base.rstrip('/')}/bot{token}"
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(40.0, connect=10.0))

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def call(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        resp = await self._client.post(f"{self._base}/{method}", json=payload or {})
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or not data.get("ok"):
            raise RuntimeError(f"Telegram API {method} failed: {data}")
        return data.get("result")

    async def get_updates(self, offset: int, timeout: int = _POLL_TIMEOUT_S) -> list[dict[str, Any]]:
        result = await self.call(
            "getUpdates",
            {
                "offset": offset,
                "timeout": timeout,
                "allowed_updates": ["message", "callback_query"],
            },
        )
        return list(result) if isinstance(result, list) else []

    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        res = await self.call("sendMessage", payload)
        return res if isinstance(res, dict) else {}

    async def send_chat_action(self, chat_id: int | str, action: str = "typing") -> None:
        await self.call("sendChatAction", {"chat_id": chat_id, "action": action})

    async def edit_message_text(
        self, chat_id: int | str, message_id: int, text: str
    ) -> dict[str, Any]:
        res = await self.call(
            "editMessageText",
            {"chat_id": chat_id, "message_id": message_id, "text": text},
        )
        return res if isinstance(res, dict) else {}

    async def get_file_bytes(self, file_id: str) -> tuple[bytes, str]:
        info = await self.call("getFile", {"file_id": file_id})
        if not isinstance(info, dict) or not info.get("file_path"):
            raise RuntimeError(f"Telegram getFile missing file_path: {info}")
        file_path = str(info["file_path"])
        file_base = self._base.replace("/bot", "/file/bot", 1)
        resp = await self._client.get(f"{file_base}/{file_path}")
        resp.raise_for_status()
        ext = Path(file_path).suffix.lstrip(".") or "ogg"
        return resp.content, ext

    async def answer_callback_query(self, callback_id: str, text: str = "") -> None:
        payload: dict[str, Any] = {"callback_query_id": callback_id}
        if text:
            payload["text"] = text[:200]
        await self.call("answerCallbackQuery", payload)


class TelegramAdapter:
    """Connects a Telegram bot to ``BrainBridge`` with allowlist and inline controls."""

    channel = "telegram"

    def __init__(
        self,
        config: TelegramConfig,
        *,
        client: TelegramClient | None = None,
        transcribe: Callable[[bytes, str], Awaitable[str]] | None = None,
        allow_from_fn: Callable[[], tuple[int, ...]] | None = None,
    ) -> None:
        self._config = config
        self._client = client or TelegramClient(config.token, api_base=config.api_base)
        self._transcribe = transcribe
        self._allow_from_fn = allow_from_fn
        self._offset: int = 0
        self._active_chat_id: int | None = config.default_chat_id
        self._pending_question_id: int | None = None
        self._status_msg: dict[int | str, int] = {}
        self._load_state()

    def active_chat_id(self) -> int | None:
        return self._active_chat_id

    def _load_state(self) -> None:
        path = self._config.state_path
        if path is None or not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(data, dict):
            if isinstance(data.get("offset"), int):
                self._offset = data["offset"]
            if self._active_chat_id is None and isinstance(data.get("active_chat_id"), int):
                self._active_chat_id = data["active_chat_id"]

    def _save_state(self) -> None:
        path = self._config.state_path
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps(
            {"offset": self._offset, "active_chat_id": self._active_chat_id},
            ensure_ascii=False,
        )
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tg_state.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(body)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def is_allowed(self, user_id: int | None, chat_id: int | None) -> bool:
        allowed = self._allow_from_fn() if self._allow_from_fn is not None else self._config.allow_from
        if not allowed:
            return True
        return (user_id in allowed) or (chat_id in allowed)

    async def send_text(self, chat_id: int | str, text: str) -> None:
        chunks = split_message(text, limit=_TELEGRAM_LIMIT)
        if not chunks:
            return
        status_id = self._status_msg.pop(chat_id, None)
        if status_id is not None:
            try:
                await self._client.edit_message_text(chat_id, status_id, chunks[0])
                chunks = chunks[1:]
            except Exception:
                pass
        for chunk in chunks:
            await self._client.send_message(chat_id, chunk)

    async def send_typing(self, chat_id: int | str) -> None:
        try:
            await self._client.send_chat_action(chat_id, "typing")
        except Exception:
            pass

    async def send_status(self, chat_id: int | str, verb: str) -> None:
        label = _("Working: {verb}…").format(verb=verb)
        existing = self._status_msg.get(chat_id)
        if existing is not None:
            try:
                await self._client.edit_message_text(chat_id, existing, label)
                return
            except Exception:
                pass
        try:
            res = await self._client.send_message(chat_id, label)
            if isinstance(res.get("message_id"), int):
                self._status_msg[chat_id] = res["message_id"]
        except Exception:
            await self.send_typing(chat_id)

    async def send_permission(
        self, chat_id: int | str, perm_id: int, what: str, reason: str = ""
    ) -> None:
        msg = _("Permission required: {what}").format(what=what or f"#{perm_id}")
        if reason:
            msg = f"{msg}\n({reason})"
        markup = {
            "inline_keyboard": [
                [
                    {"text": _("Allow"), "callback_data": f"perm:{perm_id}:1"},
                    {"text": _("Deny"), "callback_data": f"perm:{perm_id}:0"},
                ]
            ]
        }
        await self._client.send_message(chat_id, msg, reply_markup=markup)

    async def send_question(
        self, chat_id: int | str, question_id: int, what: str
    ) -> None:
        self._pending_question_id = question_id
        await self._client.send_message(chat_id, what or _("Your input is needed."))

    @staticmethod
    def _extract_message_text(msg: dict[str, Any]) -> str:
        text = str(msg.get("text") or "").strip()
        if text:
            return text
        caption = str(msg.get("caption") or "").strip()
        tags: list[str] = []
        if isinstance(msg.get("voice"), dict):
            dur = msg["voice"].get("duration", 0)
            tags.append(f"[Telegram voice message, {dur}s]")
        elif isinstance(msg.get("audio"), dict):
            title = msg["audio"].get("title") or msg["audio"].get("file_name") or "audio"
            tags.append(f"[Telegram audio: {title}]")
        elif isinstance(msg.get("document"), dict):
            name = msg["document"].get("file_name") or "file"
            tags.append(f"[Telegram document: {name}]")
        elif msg.get("photo"):
            tags.append("[Telegram photo]")
        prefix = " ".join(tags)
        if prefix and caption:
            return f"{prefix}\n{caption}"
        return prefix or caption

    async def handle_update(self, update: dict[str, Any], bridge: BrainBridge) -> None:
        uid = update.get("update_id")
        if isinstance(uid, int) and uid >= self._offset:
            self._offset = uid + 1
            self._save_state()

        if "callback_query" in update:
            await self._handle_callback(update["callback_query"], bridge)
            return

        msg = update.get("message")
        if not isinstance(msg, dict):
            return

        chat = msg.get("chat") or {}
        sender = msg.get("from") or {}
        chat_id = chat.get("id")
        user_id = sender.get("id")
        if not isinstance(chat_id, int):
            return

        if not self.is_allowed(user_id if isinstance(user_id, int) else None, chat_id):
            logger.warning("blocked unauthorized Telegram message from user=%s chat=%s", user_id, chat_id)
            await self._client.send_message(
                chat_id,
                _("Access denied. Your Telegram ID: {id}").format(id=user_id or chat_id),
            )
            return

        if self._active_chat_id != chat_id:
            self._active_chat_id = chat_id
            self._save_state()

        text = self._extract_message_text(msg)
        if not text:
            return

        if self._transcribe is not None:
            media = msg.get("voice") or msg.get("audio")
            file_id = media.get("file_id") if isinstance(media, dict) else None
            if isinstance(file_id, str) and file_id:
                await self.send_typing(chat_id)
                try:
                    raw_bytes, ext = await self._client.get_file_bytes(file_id)
                    transcript = (await self._transcribe(raw_bytes, ext)).strip()
                    if transcript:
                        caption = str(msg.get("caption") or "").strip()
                        text = f"{transcript}\n{caption}".strip() if caption else transcript
                except Exception:
                    logger.exception("Telegram voice transcription failed; falling back to tag")

        if text.startswith("/"):
            handled = await self._handle_command(chat_id, text, bridge)
            if handled:
                return

        if self._pending_question_id is not None:
            q_id = self._pending_question_id
            self._pending_question_id = None
            if await bridge.answer_question(q_id, text):
                return

        await self.send_typing(chat_id)
        await bridge.send_input(text, addressed=True)

    async def _handle_callback(self, cb: dict[str, Any], bridge: BrainBridge) -> None:
        cb_id = str(cb.get("id") or "")
        sender = cb.get("from") or {}
        msg = cb.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        user_id = sender.get("id")
        if not self.is_allowed(
            user_id if isinstance(user_id, int) else None,
            chat_id if isinstance(chat_id, int) else None,
        ):
            await self._client.answer_callback_query(cb_id, _("Access denied."))
            return

        data = str(cb.get("data") or "")
        if data.startswith("perm:"):
            parts = data.split(":")
            if len(parts) == 3 and parts[1].isdigit():
                perm_id = int(parts[1])
                allow = parts[2] == "1"
                ok = await bridge.answer_permission(perm_id, allow)
                label = _("Allowed.") if allow else _("Denied.")
                await self._client.answer_callback_query(
                    cb_id, label if ok else _("Could not send decision.")
                )
                return
        elif data.startswith("sess:"):
            sid = data[5:].strip()
            if sid:
                ok = await bridge.open_session(sid)
                await self._client.answer_callback_query(
                    cb_id, _("Session switched.") if ok else _("Failed to switch session.")
                )
                if ok and isinstance(chat_id, int):
                    await self.send_text(chat_id, _("Switched to session {id}.").format(id=sid))
                return
        await self._client.answer_callback_query(cb_id)

    async def _handle_command(self, chat_id: int, text: str, bridge: BrainBridge) -> bool:
        cmd = text.split(maxsplit=1)[0].split("@", 1)[0].lower()
        if cmd in ("/start", "/help"):
            await self.send_text(
                chat_id,
                _(
                    "Connected to {name}.\n"
                    "Commands: /status, /stop, /new, /sessions, /help"
                ).format(name=bridge.brain_name),
            )
            return True
        if cmd == "/status":
            await self.send_text(chat_id, await bridge.status_text())
            return True
        if cmd == "/stop":
            ok = await bridge.stop_work()
            await self.send_text(
                chat_id, _("Stopped.") if ok else _("Nothing is running.")
            )
            return True
        if cmd == "/new":
            sid = await bridge.new_session()
            await self.send_text(
                chat_id,
                _("Started a new session.") if sid else _("Could not create a session."),
            )
            return True
        if cmd == "/sessions":
            sessions = await bridge.list_sessions()
            if not sessions:
                await self.send_text(chat_id, _("No sessions yet."))
                return True
            rows = []
            for s in sessions[:6]:
                sid = str(s.get("id") or "")
                title = str(s.get("title") or sid or "session")[:40]
                if sid:
                    rows.append([{"text": title, "callback_data": f"sess:{sid}"}])
            await self._client.send_message(
                chat_id,
                _("Choose a session:"),
                reply_markup={"inline_keyboard": rows} if rows else None,
            )
            return True
        return False

    async def poll_forever(self, bridge: BrainBridge) -> None:
        """Long-poll Telegram updates until cancelled."""
        while True:
            try:
                updates = await self._client.get_updates(self._offset, timeout=_POLL_TIMEOUT_S)
                for upd in updates:
                    await self.handle_update(upd, bridge)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Telegram polling error; retrying in 3s")
                await asyncio.sleep(3.0)

    async def aclose(self) -> None:
        await self._client.aclose()
