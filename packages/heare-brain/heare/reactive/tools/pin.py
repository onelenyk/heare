"""Pin a conversation message to the dock."""

from __future__ import annotations

from typing import Any

from heare.reactive.tools.spec import ToolContext, ToolSpec


async def _run_pin(arguments: dict[str, Any], ctx: ToolContext) -> str:
    store = ctx.pins
    assert store is not None
    message = str(arguments.get("message", "")).strip()
    title = str(arguments.get("title", "")).strip()
    line = str(arguments.get("line", "")).strip()
    kind = str(arguments.get("kind", "")).strip()
    if message == "now":
        store.claim_self(store._sessions.active)
        return "I will pin it when I say it."
    found = store.resolve(message)
    if found is None:
        return "I could not find that message."
    session, _, _n = found.rpartition("/")
    try:
        store.add(session, found, by="model", title=title, line=line, kind=kind)
    except OverflowError:
        return "The dock is full; unpin something first."
    except LookupError:
        return "I could not find that message."
    except ValueError:
        return "That message cannot be pinned."
    return f"Pinned. There are {len(store.all())} in the dock."


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="pin",
        description=(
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
        parameters={
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": "now, latest, <session>/<n>, or a few words",
                },
                "title": {"type": "string", "description": "the chip's first line"},
                "line": {"type": "string", "description": "the chip's second line"},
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
        run=_run_pin,
        toolsets=frozenset({"voice"}),
        enabled=lambda ctx: ctx.pins is not None,
    ),
)
