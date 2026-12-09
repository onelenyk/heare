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


async def _scouts(arguments: dict, ctx: ToolContext) -> str:
    raw = arguments.get("briefs")
    briefs = [str(item).strip() for item in raw] if isinstance(raw, list) else []
    if not 2 <= len(briefs) <= 3:
        return "Failed: give two or three briefs."
    if ctx.subagents is None:
        return "Failed: parallel subagents are not available here."
    role = str(arguments.get("role") or "scout").strip().lower()
    if role not in ("scout", "reviewer"):
        return "Failed: role must be scout or reviewer."
    return await ctx.subagents(briefs, role)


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
    ToolSpec(
        name="scouts",
        description=(
            "Run two or three independent read-only scouts in parallel and "
            "return their short answers. Use only for genuinely independent "
            "questions; a single small question belongs in subagent."
        ),
        parameters={
            "type": "object",
            "required": ["briefs"],
            "properties": {
                "briefs": {"type": "array", "minItems": 2, "maxItems": 3,
                           "items": {"type": "string"}},
                "role": {"type": "string", "enum": ["scout", "reviewer"]},
            },
        },
        run=_scouts,
        read_only=True,
        enabled=lambda ctx: ctx.subagents is not None,
    ),
)
