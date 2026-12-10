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


async def _reviewers(arguments: dict, ctx: ToolContext) -> str:
    change = str(arguments.get("diff") or arguments.get("task") or "").strip()
    if not change:
        return "Failed: give a diff or a task to review."
    if ctx.subagents is None:
        return "Failed: parallel reviewers are not available here."
    briefs = [
        "Review this change for correctness and likely bugs; cite evidence.\n\n" + change,
        "Review this change for regressions, missing tests, and edge cases; cite evidence.\n\n" + change,
    ]
    return await ctx.subagents(briefs, "reviewer")


async def _worker(arguments: dict, ctx: ToolContext) -> str:
    brief = str(arguments.get("brief") or arguments.get("task") or "").strip()
    repo = str(arguments.get("repo") or "").strip()
    if not brief or not repo:
        return "Failed: worker needs a brief and a repo."
    if ctx.worker is None:
        return "Failed: workers are not available here."
    return await ctx.worker(brief, repo)


async def _workers(arguments: dict, ctx: ToolContext) -> str:
    raw = arguments.get("briefs")
    briefs = [str(item).strip() for item in raw] if isinstance(raw, list) else []
    repo = str(arguments.get("repo") or "").strip()
    if not 2 <= len(briefs) <= 3 or not repo:
        return "Failed: give two or three briefs and a repo."
    if ctx.workers is None:
        return "Failed: parallel workers are not available here."
    return await ctx.workers(briefs, repo)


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
    ToolSpec(
        name="reviewers",
        description=(
            "Run two independent read-only reviewers over a diff or task and "
            "return their findings. Use before accepting a risky change."
        ),
        parameters={
            "type": "object",
            "required": ["diff"],
            "properties": {
                "diff": {"type": "string", "description": "The diff or a short task to review."},
                "task": {"type": "string", "description": "Alias for diff."},
            },
        },
        run=_reviewers,
        read_only=True,
        enabled=lambda ctx: ctx.subagents is not None,
    ),
    ToolSpec(
        name="worker",
        description=(
            "Run one writable coding worker in a disposable git worktree and "
            "return its summary, commit and patch. The person approves the "
            "spawn; inside the worktree the worker writes and runs checks, "
            "while a path outside asks again. The main tree is never changed."
        ),
        parameters={
            "type": "object",
            "required": ["brief", "repo"],
            "properties": {
                "brief": {"type": "string", "description": "The coding task."},
                "repo": {"type": "string", "description": "Git repository path."},
            },
        },
        run=_worker,
        read_only=False,
        enabled=lambda ctx: ctx.worker is not None,
    ),
    ToolSpec(
        name="workers",
        description=(
            "Run two or three independent writable coding workers in separate "
            "worktrees and return their summaries and patches. The person "
            "approves the spawn; inside a worktree each writes and runs checks. "
            "Use only for disjoint changes."
        ),
        parameters={
            "type": "object",
            "required": ["briefs", "repo"],
            "properties": {
                "briefs": {"type": "array", "minItems": 2, "maxItems": 3,
                           "items": {"type": "string"}},
                "repo": {"type": "string", "description": "Git repository path."},
            },
        },
        run=_workers,
        read_only=False,
        enabled=lambda ctx: ctx.workers is not None,
    ),
)
