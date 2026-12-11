"""Run tree feature: what the brain's children did, and how each one ended."""

from __future__ import annotations

from typing import TYPE_CHECKING

from heare.core.i18n import N_, _
from heare.features import Feature, Features
from heare.reactive.agent.run_store import Run

if TYPE_CHECKING:
    from heare.brain import Brain

_ROLES = {
    "orchestrator": N_("orchestrator"),
    "scout": N_("scout"),
    "reviewer": N_("reviewer"),
    "worker": N_("worker"),
    "merge": N_("merge"),
}
_STATES = {
    "queued": N_("queued"),
    "running": N_("running"),
    "done": N_("done"),
    "failed": N_("failed"),
    "stopped": N_("stopped"),
    "interrupted": N_("interrupted"),
    "partial": N_("partial"),
}
_DEPTH = 3
_LIMIT = 40
_SUMMARY_CHARS = 240


def _label(table: dict[str, str], value: str) -> str:
    return _(table[value]) if value in table else value


def _workspace(value: str) -> str:
    if value.startswith("worktree"):
        return _("worktree")
    return _("read-only") if value == "read-only" else value


def _node(run: Run) -> dict[str, object]:
    result = run.result if isinstance(run.result, dict) else {}
    summary = str(result.get("summary") or "").strip()
    usage = run.usage if isinstance(run.usage, dict) else {}
    return {
        "id": run.run_id,
        "role": run.role,
        "role_label": _label(_ROLES, run.role),
        "state": run.state,
        "state_label": _label(_STATES, run.state),
        "workspace": _workspace(run.workspace),
        "at": float(run.lease),
        "files": len(result.get("files") or []),
        "cost": float(usage.get("cost") or 0.0),
        "model": str((run.model_identity or {}).get("model") or ""),
        "step": str(run.step or ""),
        "plan": [
            {"content": str(item.get("content") or ""),
             "status": str(item.get("status") or "open")}
            for item in (run.plan or []) if isinstance(item, dict)
        ],
        "summary": summary[:_SUMMARY_CHARS] + ("…" if len(summary) > _SUMMARY_CHARS else ""),
        "children": [],
    }


def _tree(runs: list[Run]) -> list[dict[str, object]]:
    """Attach each run to its parent; an unknown parent is a root."""
    nodes = {run.run_id: _node(run) for run in runs}

    def attach(node: dict[str, object], level: int, path: set[str]) -> None:
        if level >= _DEPTH:
            return
        for run in runs:
            if run.parent_run_id != node["id"]:
                continue
            child = nodes[run.run_id]
            if child["id"] in path:  # a cycle is a broken journal, not a tree
                continue
            node["children"].append(child)  # type: ignore[union-attr]
            attach(child, level + 1, path | {str(child["id"])})

    roots: list[dict[str, object]] = []
    for run in runs:
        if run.parent_run_id not in nodes:
            roots.append(nodes[run.run_id])
            attach(roots[-1], 0, {run.run_id})
    return roots


def build(brain: Brain, features: Features) -> Feature:
    def read() -> dict[str, object]:
        runs = brain._run_store().recent(limit=_LIMIT)
        return {
            "state": "ready",
            "note": _("runs: {n}").format(n=len(runs)) if runs else _("no runs yet"),
            "empty": _("no runs yet"),
            "labels": {"files": _("files"), "step": _("step"), "plan": _("plan")},
            "runs": _tree(runs),
        }

    async def write(name: str, value: object) -> None:
        raise ValueError(f"unknown action: {name}")

    return Feature(
        id="runs",
        title=N_("Runs"),
        about=N_("What the brain's children did, and how each one ended."),
        group="work",
        order=10,
        read=read,
        write=write,
        ui="runs.js",
        css="runs.css",
    )
