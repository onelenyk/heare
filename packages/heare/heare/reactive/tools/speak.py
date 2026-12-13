"""Speak a message aloud through the voice output during the current turn."""

from __future__ import annotations

from typing import Any

from heare.reactive.tools.spec import ToolContext, ToolSpec


async def _run_speak(arguments: dict[str, Any], ctx: ToolContext) -> str:
    text = str(arguments.get("text") or "").strip()
    if not text:
        return "Empty text ignored."
    if ctx.speak_aloud is None:
        return "Voice output is unavailable."
    return await ctx.speak_aloud(text)


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="speak",
        description=(
            "Speak a message aloud through the voice output immediately, even when the "
            "microphone is muted or the conversation is in text chat. Use when the person "
            "asks you to say or read something aloud. After calling this, reply with an "
            "empty message unless you also need to write something separate in chat."
        ),
        parameters={
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "The exact text to speak aloud.",
                },
            },
            "required": ["text"],
        },
        run=_run_speak,
        toolsets=frozenset({"voice"}),
    ),
)
