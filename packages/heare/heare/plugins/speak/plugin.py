"""Speak a message aloud through the voice output during the current turn."""

from __future__ import annotations

from typing import Any

async def setup(plugin: Any) -> None:
    chat = plugin.service("chat")

    async def run(call: Any, args: dict[str, Any]) -> str:
        text = str(args.get("text") or "").strip()
        if not text:
            return "Empty text ignored."
        return await chat.speak_aloud(text)

    plugin.skill(
        name="speak",
        model="speak",
        about=(
            "Speak a message aloud through the voice output immediately, even when the "
            "microphone is muted or the conversation is in text chat. Use when the person "
            "asks you to say or read something aloud. After calling this, reply with an "
            "empty message unless you also need to write something separate in chat."
        ),
        params={
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "The exact text to speak aloud.",
                },
            },
            "required": ["text"],
        },
        effect="local",
        tier="read",
        toolsets=["voice"],
        run=run,
    )
