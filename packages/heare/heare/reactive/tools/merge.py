"""Merge a reviewed worker commit, and undo the last merge from here."""

from __future__ import annotations

from heare.reactive.tools.spec import ToolContext, ToolSpec


async def _merge(arguments: dict, ctx: ToolContext) -> str:
    repo = str(arguments.get("repo") or "").strip()
    sha = str(arguments.get("sha") or "").strip()
    target = str(arguments.get("target") or "").strip()
    check = str(arguments.get("check") or "").strip()
    reviewed = str(arguments.get("reviewed") or "").strip()
    if not repo or not sha or not target or not check:
        return "Failed: merge needs a repo, a sha, a target branch and a check command."
    if reviewed != sha:
        return ("Failed: the review names a different commit. Review this sha "
                "first and pass the same sha as reviewed.")
    if ctx.merge is None:
        return "Failed: merging is not available here."
    return await ctx.merge(repo, sha, target, check, reviewed)


async def _rollback(arguments: dict, ctx: ToolContext) -> str:
    repo = str(arguments.get("repo") or "").strip()
    target = str(arguments.get("target") or "").strip()
    merge_sha = str(arguments.get("merge") or "").strip()
    previous = str(arguments.get("previous") or "").strip()
    if not repo or not target or not merge_sha or not previous:
        return "Failed: rollback needs a repo, a target, the merge and the previous head."
    if ctx.merge_rollback is None:
        return "Failed: merging is not available here."
    return await ctx.merge_rollback(repo, target, merge_sha, previous)


TOOLS = (
    ToolSpec(
        name="merge",
        description=(
            "Merge one reviewed worker commit into a branch. The check runs on "
            "the merge commit and the branch moves only if it passes; a secret "
            "path or the deploy surface always waits for the person. A clean "
            "checkout of the target follows the merge; local changes or an "
            "untracked file in the way wait for the person. "
            "Pass the same sha you gave the reviewers as reviewed."
        ),
        parameters={
            "type": "object",
            "required": ["repo", "sha", "target", "check", "reviewed"],
            "properties": {
                "repo": {"type": "string", "description": "Git repository path."},
                "sha": {"type": "string", "description": "The worker commit to merge."},
                "target": {"type": "string", "description": "Branch to merge into."},
                "check": {"type": "string",
                          "description": "The project's check command, run on the merge commit."},
                "reviewed": {"type": "string",
                             "description": "The sha the reviewers actually read."},
            },
        },
        run=_merge,
        toolsets=frozenset({"voice"}),
        acknowledging=True,
        consent=True,
    ),
    ToolSpec(
        name="merge_rollback",
        description=(
            "Undo a merge made here, but only if the branch still points at that "
            "merge; the previous head comes from the merge result."
        ),
        parameters={
            "type": "object",
            "required": ["repo", "target", "merge", "previous"],
            "properties": {
                "repo": {"type": "string", "description": "Git repository path."},
                "target": {"type": "string", "description": "Branch the merge moved."},
                "merge": {"type": "string", "description": "The merge commit to undo."},
                "previous": {"type": "string", "description": "The head before that merge."},
            },
        },
        run=_rollback,
        toolsets=frozenset({"voice"}),
        acknowledging=True,
        consent=True,
    ),
)
