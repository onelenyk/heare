"""Send an immediate chat message during the current turn."""

from __future__ import annotations

from typing import Any

from heare.reactive.tools.spec import ToolContext, ToolSpec


async def _run_send_message(arguments: dict[str, Any], ctx: ToolContext) -> str:
    text = str(arguments.get("text") or "").strip()
    if not text:
        return "Empty message ignored."
    if ctx.sent_in_turn >= 20:
        return "Message limit (20) reached for this turn."
    ctx.sent_in_turn += 1
    ctx.state.emit("said", text=text, channel="chat")
    if ctx.record_said is not None:
        await ctx.record_said(text, "chat")
    return f"Sent ({ctx.sent_in_turn})."


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="send_message",
        description=(
            "Send a text message to the chat immediately during this turn (not spoken aloud). "
            "Use when the person asks to write something in chat instead of saying it aloud, "
            "or asks for multiple separate messages (e.g. one item per message)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "The exact text of the message to send.",
                },
            },
            "required": ["text"],
        },
        run=_run_send_message,
        toolsets=frozenset(),
    ),
)
