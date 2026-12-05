"""Tests for ``heare-gateway`` (``BrainBridge``, ``split_message``, ``TelegramAdapter``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from heare.gateway.base import BrainBridge, split_message
from heare.gateway.telegram import TelegramAdapter, TelegramConfig


class _FakeTelegramClient:
    def __init__(self) -> None:
        self.sent: list[tuple[int | str, str, dict | None]] = []
        self.edited: list[tuple[int | str, int, str]] = []
        self.actions: list[tuple[int | str, str]] = []
        self.callbacks: list[tuple[str, str]] = []

    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.sent.append((chat_id, text, reply_markup))
        return {"message_id": len(self.sent)}

    async def edit_message_text(
        self, chat_id: int | str, message_id: int, text: str
    ) -> dict[str, Any]:
        self.edited.append((chat_id, message_id, text))
        return {"message_id": message_id}

    async def get_file_bytes(self, file_id: str) -> tuple[bytes, str]:
        return b"ogg-audio", "ogg"

    async def send_chat_action(self, chat_id: int | str, action: str = "typing") -> None:
        self.actions.append((chat_id, action))

    async def answer_callback_query(self, callback_id: str, text: str = "") -> None:
        self.callbacks.append((callback_id, text))

    async def aclose(self) -> None:
        pass


class _FakeResp:
    def __init__(self, payload: Any = None, ok: bool = True) -> None:
        self._payload = payload if payload is not None else {}
        self.is_success = ok

    def json(self) -> Any:
        return self._payload


class _FakeWireClient:
    def __init__(self) -> None:
        self.gets: list[str] = []

    async def get(self, url: str, timeout: float = 10.0) -> _FakeResp:
        self.gets.append(url)
        if url.endswith("/api/sessions"):
            return _FakeResp({"sessions": [{"id": "s1", "title": "Main"}]})
        if url.endswith("/api/state"):
            return _FakeResp({"phase": "idle", "tasks": {"1": {"status": "running"}}})
        return _FakeResp({})


class _FakeWire:
    def __init__(self) -> None:
        self.base = "http://127.0.0.1:9790"
        self.name = "Heare"
        self.client = _FakeWireClient()
        self.posts: list[tuple[str, dict]] = []
        self.reported: list[dict] = []

    async def post(self, path: str, body: dict | None = None, timeout: float | None = None) -> _FakeResp:
        self.posts.append((path, body or {}))
        if path == "/api/sessions":
            return _FakeResp({"id": "s-new"})
        return _FakeResp({"ok": True})

    def report(self, values: dict | None = None) -> None:
        if values is not None:
            self.reported.append(dict(values))


def test_split_message_respects_limit_and_boundaries():
    assert split_message("") == []
    assert split_message("hello", limit=10) == ["hello"]
    long_text = ("Paragraph one.\n\n" + "word " * 20).strip()
    parts = split_message(long_text, limit=40)
    assert len(parts) >= 2
    assert all(len(p) <= 40 for p in parts)


@pytest.mark.asyncio
async def test_telegram_allowlist_blocks_unauthorized_users(tmp_path: Path):
    client = _FakeTelegramClient()
    adapter = TelegramAdapter(
        TelegramConfig(token="tok", allow_from=(111,), state_path=tmp_path / "tg.json"),
        client=client,  # type: ignore[arg-type]
    )
    wire = _FakeWire()
    bridge = BrainBridge(adapter)
    bridge.attach(wire)  # type: ignore[arg-type]

    await adapter.handle_update(
        {
            "update_id": 10,
            "message": {"chat": {"id": 999}, "from": {"id": 999}, "text": "hello"},
        },
        bridge,
    )
    assert wire.posts == []
    assert len(client.sent) == 1
    assert "999" in client.sent[0][1]

    # Empty allow_from permits everyone until IDs are configured
    open_adapter = TelegramAdapter(
        TelegramConfig(token="tok", allow_from=(), state_path=tmp_path / "tg2.json"),
        client=client,  # type: ignore[arg-type]
    )
    await open_adapter.handle_update(
        {
            "update_id": 11,
            "message": {"chat": {"id": 999}, "from": {"id": 999}, "text": "hello"},
        },
        bridge,
    )
    assert wire.posts[-1][1]["text"] == "hello"


@pytest.mark.asyncio
async def test_telegram_forwards_text_voice_commands_and_persists_state(tmp_path: Path):
    state_path = tmp_path / "tg.json"
    client = _FakeTelegramClient()
    adapter = TelegramAdapter(
        TelegramConfig(token="tok", allow_from=(111,), state_path=state_path),
        client=client,  # type: ignore[arg-type]
    )
    wire = _FakeWire()
    bridge = BrainBridge(adapter)
    bridge.attach(wire)  # type: ignore[arg-type]

    # Text message
    await adapter.handle_update(
        {"update_id": 1, "message": {"chat": {"id": 111}, "from": {"id": 111}, "text": "hi"}},
        bridge,
    )
    assert wire.posts[-1] == (
        "/api/input",
        {"channel": "telegram", "kind": "heard", "text": "hi", "addressed": True},
    )

    # Voice note
    await adapter.handle_update(
        {
            "update_id": 2,
            "message": {
                "chat": {"id": 111},
                "from": {"id": 111},
                "voice": {"duration": 12},
            },
        },
        bridge,
    )
    assert "[Telegram voice message, 12s]" in wire.posts[-1][1]["text"]

    # Commands: /stop, /new, /sessions, /status
    await adapter.handle_update(
        {"update_id": 3, "message": {"chat": {"id": 111}, "from": {"id": 111}, "text": "/stop"}},
        bridge,
    )
    assert wire.posts[-1][0] == "/api/stop"

    await adapter.handle_update(
        {"update_id": 4, "message": {"chat": {"id": 111}, "from": {"id": 111}, "text": "/sessions"}},
        bridge,
    )
    assert client.sent[-1][2]["inline_keyboard"][0][0]["callback_data"] == "sess:s1"

    # Reload from persisted state
    adapter2 = TelegramAdapter(
        TelegramConfig(token="tok", allow_from=(111,), state_path=state_path),
        client=client,  # type: ignore[arg-type]
    )
    assert adapter2._offset == 5
    assert adapter2.active_chat_id() == 111


@pytest.mark.asyncio
async def test_bridge_events_permissions_and_questions(tmp_path: Path):
    client = _FakeTelegramClient()
    adapter = TelegramAdapter(
        TelegramConfig(token="tok", allow_from=(111,), default_chat_id=111),
        client=client,  # type: ignore[arg-type]
    )
    wire = _FakeWire()
    bridge = BrainBridge(adapter)
    bridge.attach(wire)  # type: ignore[arg-type]

    bridge.on_event({"kind": "said", "text": "Done!"})
    bridge.on_event({"kind": "permission", "id": 7, "what": "run rm", "why": "cleanup"})
    bridge.on_event({"kind": "question", "id": 9, "what": "Which branch?"})
    await bridge.settle()

    assert any("Done!" in text for _, text, _ in client.sent)
    perm_msgs = [m for m in client.sent if m[2] is not None]
    assert perm_msgs[0][2]["inline_keyboard"][0][0]["callback_data"] == "perm:7:1"

    # Callback approves permission
    await adapter.handle_update(
        {
            "update_id": 20,
            "callback_query": {
                "id": "cb1",
                "from": {"id": 111},
                "message": {"chat": {"id": 111}},
                "data": "perm:7:1",
            },
        },
        bridge,
    )
    assert ("/api/permission/7", {"allow": True}) in wire.posts

    # Next text answers pending question 9
    await adapter.handle_update(
        {"update_id": 21, "message": {"chat": {"id": 111}, "from": {"id": 111}, "text": "main"}},
        bridge,
    )
    assert ("/api/answer/9", {"answer": "main"}) in wire.posts

    # Toggle enabled off via control event
    bridge.on_event({"kind": "control", "channel": "telegram", "name": "enabled", "value": False})
    assert bridge.enabled is False
    assert wire.reported[-1] == {"enabled": False}


@pytest.mark.asyncio
async def test_live_status_edits_into_final_reply_and_transcribes_voice():
    client = _FakeTelegramClient()

    async def fake_stt(data: bytes, ext: str) -> str:
        assert data == b"ogg-audio" and ext == "ogg"
        return "remind me about the deploy"

    adapter = TelegramAdapter(
        TelegramConfig(token="tok", allow_from=(111,), default_chat_id=111),
        client=client,  # type: ignore[arg-type]
        transcribe=fake_stt,
    )
    wire = _FakeWire()
    bridge = BrainBridge(adapter)
    bridge.attach(wire)  # type: ignore[arg-type]

    # Voice note gets transcribed
    await adapter.handle_update(
        {
            "update_id": 30,
            "message": {
                "chat": {"id": 111},
                "from": {"id": 111},
                "voice": {"file_id": "f1", "duration": 4},
            },
        },
        bridge,
    )
    assert wire.posts[-1][1]["text"] == "remind me about the deploy"

    # Verb creates status message, second verb updates it, final said replaces it
    bridge.on_event({"kind": "verb", "name": "session_search"})
    await bridge.settle()
    bridge.on_event({"kind": "verb", "name": "memory"})
    await bridge.settle()
    bridge.on_event({"kind": "said", "text": "All set."})
    await bridge.settle()

    assert len(client.sent) == 1
    assert client.edited[-1] == (111, 1, "All set.")
