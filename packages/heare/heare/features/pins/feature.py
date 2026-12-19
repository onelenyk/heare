"""Pins: an anchor to a message, not a copy of it.

A pinned message stays in its session; the pin only says it matters.  The
model pins a message with the ``pin`` tool and lists the dock with ``pins``;
the person reads the dock and unpins with the panel's ``unpin`` action.
"""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

NAME = "pins"
ABOUT = "Pinned messages from the talk, kept at hand in a dock."
NEEDS = ("store", "time", "sessions")

PER_SESSION = 12
TOTAL = 40
CLAIM_TTL = 120.0
_ID = re.compile(r"^[0-9a-f]{32}/\d+$")


def describe(row: dict[str, Any]) -> tuple[str, str, str]:
    """What a chip says when neither the model nor the person said it."""
    text = str(row.get("text") or "").strip()
    artifact = row.get("artifact") or {}
    kind = str(artifact.get("label") or row.get("kind") or "text")
    title = str(artifact.get("title") or artifact.get("name")
                or (text.splitlines()[0][:46] if text else "")).strip()
    line = str(artifact.get("line") or "").strip()
    if not line and text:
        line = text.splitlines()[0][:60]
    return title or "A message", line, kind


async def setup(k: Any) -> dict[str, Any]:
    sessions = k.service("sessions")
    store = k.store()
    pins: list[dict[str, Any]] = [
        row for row in await store.get("pins", []) if isinstance(row, dict)
    ]

    async def keep() -> None:
        await store.put("pins", pins)

    # A pins.json written by the old PinStore lives beside the sessions; move
    # it into the feature store once, keeping its rows as they are.
    legacy = Path(getattr(sessions, "root", "") or "") / "pins.json"
    migrated = await store.get("_legacy_done", False)
    if not pins and not migrated and legacy.is_file():
        try:
            saved = json.loads(legacy.read_text(encoding="utf-8"))
            rows = saved.get("pins") if isinstance(saved, dict) else None
            if isinstance(rows, list):
                pins[:] = [row for row in rows
                           if isinstance(row, dict) and row.get("id")]
                if pins:
                    await keep()
        except (OSError, ValueError):
            pass
        await store.put("_legacy_done", True)

    known = {entry["id"] for entry in sessions.listed()}
    kept = [pin for pin in pins if pin.get("session") in known]
    if len(kept) != len(pins):
        pins[:] = kept
        await keep()

    def row(message: str) -> dict[str, Any] | None:
        if not message:
            return None
        session, _, n = message.rpartition("/")
        if not session or not n.isdigit():
            return None
        return sessions.message(session, int(n))

    async def expire() -> None:
        cutoff = k.now() - CLAIM_TTL
        kept = [p for p in pins
                if not (p.get("self") and not p.get("message")
                        and p.get("at", 0) < cutoff)]
        if len(kept) != len(pins):
            pins[:] = kept
            await keep()

    async def all_pins() -> list[dict[str, Any]]:
        await expire()
        out: list[dict[str, Any]] = []
        for pin in pins:
            if pin.get("self") and not pin.get("message"):
                continue
            item = dict(pin)
            found = row(str(item.get("message") or ""))
            if found is None:
                item["missing"] = True
            else:
                artifact = found.get("artifact") or {}
                if artifact:
                    item["artifact"] = artifact
            out.append(item)
        return out

    def resolve(text: str) -> str | None:
        needle = str(text or "").strip()
        if not needle:
            return None
        if needle == "now":
            return "now"
        rows = sessions.read(sessions.active)
        if needle == "latest":
            return rows[-1]["id"] if rows else None
        if _ID.fullmatch(needle):
            return needle if row(needle) is not None else None
        words = re.sub(r"\s+", " ", needle.lower())
        if len(words) < 4:
            return None
        for found in reversed(rows):
            artifact = found.get("artifact") or {}
            hay = re.sub(
                r"\s+", " ",
                f"{found.get('text', '')} {artifact.get('title', '')}".lower(),
            )
            if words in hay:
                return found["id"]
        return None

    async def add(session: str, message: str, *, by: str = "person",
                  title: str = "", line: str = "", kind: str = "") -> dict[str, Any]:
        message = str(message or "").strip()
        if not message:
            raise ValueError("a message is needed")
        found = row(message)
        if found is None:
            raise LookupError("no such message")
        if by == "person" and (kind or found.get("kind")) == "ask":
            raise ValueError("an ask cannot be pinned")
        for pin in pins:
            if pin.get("message") != message or pin.get("self"):
                continue
            if title:
                pin["title"] = title[:80]
            if line:
                pin["line"] = line[:60]
            if kind:
                pin["kind"] = kind
            await keep()
            return pin
        if (sum(p.get("session") == session for p in pins) >= PER_SESSION
                or len(pins) >= TOTAL):
            raise OverflowError("the dock is full")
        fallback = describe(found)
        pin = {
            "id": uuid.uuid4().hex[:12], "session": session, "message": message,
            "order": max((p.get("order", 0) for p in pins), default=0) + 1,
            "created_at": k.now(), "by": by,
            "title": (title or fallback[0])[:80],
            "line": (line or fallback[1])[:60],
            "kind": kind or fallback[2],
        }
        pins.append(pin)
        await keep()
        return pin

    async def remove(pin_id: str) -> bool:
        for i, pin in enumerate(pins):
            if pin.get("id") != pin_id:
                continue
            pins.pop(i)
            await keep()
            return True
        return False

    async def drop_session(session: str) -> int:
        before = len(pins)
        pins[:] = [p for p in pins if p.get("session") != session]
        dropped = before - len(pins)
        if dropped:
            await keep()
        return dropped

    async def prune() -> int:
        known = {entry["id"] for entry in sessions.listed()}
        before = len(pins)
        pins[:] = [p for p in pins if p.get("session") in known]
        dropped = before - len(pins)
        if dropped:
            await keep()
        return dropped

    async def claim_self(session: str) -> None:
        await expire()
        pins[:] = [p for p in pins
                   if not (p.get("self") and p.get("session") == session)]
        pins.append({"session": session, "message": "", "self": True,
                     "at": k.now()})
        await keep()

    async def bind_self(session: str, message: str) -> dict[str, Any] | None:
        found = row(message)
        if found is None:
            return None
        for pin in pins:
            if not (pin.get("self") and pin.get("session") == session
                    and not pin.get("message")):
                continue
            fallback = describe(found)
            pin.pop("self", None)
            pin.pop("at", None)
            pin.update({
                "id": uuid.uuid4().hex[:12], "message": message,
                "order": max((p.get("order", 0) for p in pins), default=0) + 1,
                "created_at": k.now(), "by": "model",
                "title": fallback[0], "line": fallback[1], "kind": fallback[2],
            })
            await keep()
            return pin
        return None

    async def run_pin(call: Any, args: dict[str, Any]) -> str:
        message = str(args.get("message", "")).strip()
        title = str(args.get("title", "")).strip()
        line = str(args.get("line", "")).strip()
        kind = str(args.get("kind", "")).strip()
        if message == "now":
            await claim_self(sessions.active)
            return "I will pin it when I say it."
        found = resolve(message)
        if found is None:
            return "I could not find that message."
        session, _, _n = found.rpartition("/")
        try:
            await add(session, found, by="model", title=title, line=line, kind=kind)
        except OverflowError:
            return "The dock is full; unpin something first."
        except LookupError:
            return "I could not find that message."
        except ValueError:
            return "That message cannot be pinned."
        return f"Pinned. There are {len(await all_pins())} in the dock."

    async def run_pins(call: Any, args: dict[str, Any]) -> list[dict[str, Any]]:
        return await all_pins()

    async def add_person(value: Any) -> dict[str, Any]:
        data = value if isinstance(value, dict) else {"message": value}
        message = str(data.get("message", "")).strip()
        if not message:
            raise ValueError("a message is needed")
        session = str(data.get("session") or message.rpartition("/")[0])
        try:
            pin = await add(
                session, message, by="person",
                title=str(data.get("title", "")),
                line=str(data.get("line", "")),
                kind=str(data.get("kind", "")),
            )
        except (LookupError, ValueError, OverflowError) as exc:
            raise ValueError(str(exc)) from None
        return {"ok": True, "pin": pin}

    async def read_panel() -> dict[str, Any]:
        return {"state": "ready", "items": await all_pins()}

    async def act_panel(name: str, value: Any) -> dict[str, Any]:
        if name in ("unpin", "remove"):
            return {"ok": await remove(str(value or ""))}
        if name in ("add", "pin"):
            return await add_person(value)
        raise ValueError(f"unknown action: {name}")

    async def on_assistant_saved(call: Any, data: Any) -> None:
        payload = data if isinstance(data, dict) else {}
        session = str(payload.get("session", ""))
        message = str(payload.get("message", ""))
        if session and message:
            await bind_self(session, message)

    async def on_session_dropped(call: Any, data: Any) -> None:
        payload = data if isinstance(data, dict) else {}
        session = str(payload.get("session", ""))
        if session:
            await drop_session(session)

    return {
        "tools": [
            {
                "name": "pin",
                "model": "pin",
                "about": (
                    "Pin a message from this conversation so it stays at hand in the "
                    "dock above the talk. Use it when the person says keep/save/pin "
                    "this, or when you draw something worth returning to. Pin the "
                    "message, never a copy: the pin follows the message and dies with "
                    "its session. `message` is «now» for the reply you are writing, "
                    "«latest» for the last message, an id from a previous answer, or a "
                    "few of its words. `title` and `line` are what the person reads on "
                    "the chip, in their language; do not pin small talk, apologies, or "
                    "more than a few things."
                ),
                "params": {
                    "type": "object",
                    "properties": {
                        "message": {
                            "type": "string",
                            "description": "now, latest, <session>/<n>, or a few words",
                        },
                        "title": {"type": "string",
                                  "description": "the chip's first line"},
                        "line": {"type": "string",
                                 "description": "the chip's second line"},
                        "kind": {
                            "type": "string",
                            "enum": [
                                "text", "html", "table", "weather", "image", "audio",
                                "video", "link", "ask", "step", "game",
                            ],
                        },
                    },
                    "required": ["message"],
                },
                "effect": "local",
                "toolsets": ["voice"],
                "run": run_pin,
            },
            {
                "name": "pins",
                "model": "pins",
                "about": "List the messages pinned in the dock",
                "params": {"type": "object", "properties": {}},
                "effect": "local",
                "toolsets": ["voice"],
                "run": run_pins,
            },
        ],
        "panel": {
            "title": "Pins",
            "group": "work",
            "read": read_panel,
            "act": act_panel,
            "effect": "local",
            "ui": None,
        },
        "hooks": {
            "assistant_saved": on_assistant_saved,
            "session_dropped": on_session_dropped,
        },
    }
