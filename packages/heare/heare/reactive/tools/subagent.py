"""Spawn one bounded read-only scout/reviewer over the same native tools."""

from __future__ import annotations

from heare.reactive.tools.spec import ToolContext, ToolSpec


async def _subagent(arguments: dict, ctx: ToolContext) -> str:
    brief = str(arguments.get("brief") or arguments.get("task") or "").strip()
    if not brief:
        return "Failed: no brief."
    if ctx.subagent is None:
        return "Failed: subagents are not available here."
    role = str(arguments.get("role") or "scout").strip().lower()
    if role not in ("scout", "reviewer"):
        return "Failed: role must be scout or reviewer."
    return await ctx.subagent(brief, role)


TOOLS = (
    ToolSpec(
        name="subagent",
        description=(
            "Send one bounded read-only scout or reviewer to inspect files and "
            "return a short answer. Use it when a search would flood the main "
            "context; do not use it for small tasks."
        ),
        parameters={
            "type": "object",
            "required": ["brief"],
            "properties": {
                "brief": {"type": "string", "description": "Exactly what to find out."},
                "role": {"type": "string", "enum": ["scout", "reviewer"]},
            },
        },
        run=_subagent,
        read_only=True,
        enabled=lambda ctx: ctx.subagent is not None,
    ),
)
