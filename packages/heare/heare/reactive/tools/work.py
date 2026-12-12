"""Start, wait on and stop one WorkLoop: an orchestrator for a whole task."""

from __future__ import annotations

from heare.reactive.tools.spec import ToolContext, ToolSpec

# The tools part may not import the agent part where the budget contract lives
# (heare.reactive.agent.contracts.MAX_ROOT_STEPS); mirror that ceiling here.
_MAX_ROOT_STEPS = 60


async def _work(arguments: dict, ctx: ToolContext) -> str:
    brief = str(arguments.get("brief") or arguments.get("task") or "").strip()
    repo = str(arguments.get("repo") or "").strip()
    background = bool(arguments.get("background", False))
    steps = arguments.get("steps", 24)
    if not brief:
        return "Failed: give the orchestrator a brief."
    if ctx.work is None:
        return "Failed: a WorkLoop is not available here."
    try:
        count = min(_MAX_ROOT_STEPS, max(4, int(steps)))
    except (TypeError, ValueError):
        count = 24
    return await ctx.work(brief, repo, background, count)


async def _wait(arguments: dict, ctx: ToolContext) -> str:
    run = str(arguments.get("run") or "").strip()
    if not run:
        return "Failed: name the work to wait for."
    if ctx.wait_work is None:
        return "Failed: waiting on work is not available here."
    try:
        timeout = max(1.0, float(arguments.get("timeout", 120)))
    except (TypeError, ValueError):
        timeout = 120.0
    return await ctx.wait_work(run, timeout)


async def _steer(arguments: dict, ctx: ToolContext) -> str:
    run = str(arguments.get("run") or "").strip()
    text = str(arguments.get("text") or "").strip()
    if not run or not text:
        return "Failed: give the work and what should change."
    if ctx.steer_work is None:
        return "Failed: steering work is not available here."
    return await ctx.steer_work(run, text)


async def _resume(arguments: dict, ctx: ToolContext) -> str:
    run = str(arguments.get("run") or "").strip()
    if not run:
        return "Failed: name the interrupted work."
    if ctx.resume_work is None:
        return "Failed: resuming work is not available here."
    return await ctx.resume_work(run)


async def _stop(arguments: dict, ctx: ToolContext) -> str:
    run = str(arguments.get("run") or "").strip()
    if not run:
        return "Failed: name the work to stop."
    if ctx.stop_work is None:
        return "Failed: stopping work is not available here."
    return await ctx.stop_work(run)


TOOLS = (
    ToolSpec(
        name="work",
        description=(
            "Start a WorkLoop for one task: it plans, sends read-only scouts, "
            "reviewers and workers, waits for them, and returns one synthesis. "
            "Use background when the person should keep talking; then wait_work "
            "collects the result."
        ),
        parameters={
            "type": "object",
            "required": ["brief"],
            "properties": {
                "brief": {"type": "string", "description": "The task, its scope and acceptance."},
                "repo": {"type": "string", "description": "Repository path, when the task changes code."},
                "background": {"type": "boolean",
                               "description": "Return a run id now instead of waiting."},
                "steps": {"type": "integer", "minimum": 4, "maximum": _MAX_ROOT_STEPS,
                          "description": "Step budget for the orchestrator (default 24, at most 60)."},
            },
        },
        run=_work,
        read_only=False,
    ),
    ToolSpec(
        name="wait_work",
        description=("Wait for a WorkLoop to finish and return its synthesis, "
                     "or say it is still running when the wait times out."),
        parameters={
            "type": "object",
            "required": ["run"],
            "properties": {
                "run": {"type": "string", "description": "The run id work returned."},
                "timeout": {"type": "number", "description": "Seconds to wait (default 120)."},
            },
        },
        run=_wait,
        read_only=True,
    ),
    ToolSpec(
        name="steer_work",
        description=(
            "Change the course of a running WorkLoop: the orchestrator reads the "
            "words before its next step. It cannot cut a model call in half."
        ),
        parameters={
            "type": "object",
            "required": ["run", "text"],
            "properties": {
                "run": {"type": "string", "description": "The work run id."},
                "text": {"type": "string", "description": "What should change, in the person's words."},
            },
        },
        run=_steer,
        read_only=False,
    ),
    ToolSpec(
        name="resume_work",
        description=(
            "Start a WorkLoop again from the brief an interrupted run kept. "
            "The old run stays as history; the new one names it in resumed_from."
        ),
        parameters={
            "type": "object",
            "required": ["run"],
            "properties": {"run": {"type": "string",
                                   "description": "The interrupted run id."}},
        },
        run=_resume,
        read_only=False,
    ),
    ToolSpec(
        name="stop_work",
        description="Stop a WorkLoop and every child it started.",
        parameters={
            "type": "object",
            "required": ["run"],
            "properties": {"run": {"type": "string", "description": "The work run id."}},
        },
        run=_stop,
        read_only=False,
    ),
)
