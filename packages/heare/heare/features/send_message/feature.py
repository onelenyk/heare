"""Send an immediate chat message during the current turn."""

from __future__ import annotations

from typing import Any

NAME = "send_message"
ABOUT = "Send a chat message during the current turn."
NEEDS = ("chat",)

LIMIT = 20


async def setup(k: Any) -> dict[str, Any]:
    chat = k.service("chat")
    sent: dict[str, int] = {}

    async def run(call: Any, args: dict[str, Any]) -> str:
        text = str(args.get("text") or "").strip()
        if not text:
            return "Empty message ignored."
        count = sent.get(call.trace, 0)
        if count >= LIMIT:
            return f"Message limit ({LIMIT}) reached for this turn."
        count += 1
        sent[call.trace] = count
        chat.emit_said(text, "chat")
        await chat.record_said(text, "chat")
        return f"Sent ({count})."

    return {
        "tools": [
            {
                "name": "send_message",
                "model": "send_message",
                "about": (
                    "Send a text message to the chat immediately during this turn (not spoken aloud). "
                    "Use when the person asks to write something in chat instead of saying it aloud, "
                    "or asks for multiple separate messages (e.g. one item per message)."
                ),
                "params": {
                    "type": "object",
                    "properties": {
                        "text": {
                            "type": "string",
                            "description": "The exact text of the message to send.",
                        },
                    },
                    "required": ["text"],
                },
                "effect": "local",
                "tier": "read",
                "toolsets": [],
                "run": run,
            },
        ]
    }
