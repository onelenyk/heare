"""Runs as a plugin feature: the tree of the brain's children and how each ended."""

from __future__ import annotations

from typing import Any, TypedDict

from heare.core.i18n import N_, _
from heare.reactive.agent.run_store import Run

_ROLES = {
    "work": N_("work"),
    "research": N_("research"),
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


class _Node(TypedDict):
    id: str
    role: str
    role_label: str
    state: str
    state_label: str
    workspace: str
    at: float
    files: int
    model: str
    summary: str
    children: list[_Node]


def _label(table: dict[str, str], value: str) -> str:
    return _(table[value]) if value in table else value


def _workspace(value: str) -> str:
    if value.startswith("worktree"):
        return _("worktree")
    return _("read-only") if value == "read-only" else value


def _node(run: Run) -> _Node:
    result = run.result if isinstance(run.result, dict) else {}
    summary = str(result.get("summary") or "").strip()
    model_id = run.model_identity
    if isinstance(model_id, dict):
        model = str(model_id.get("model") or model_id.get("provider") or "")
    else:
        model = str(model_id or "")
    return {
        "id": run.run_id,
        "role": run.role,
        "role_label": _label(_ROLES, run.role),
        "state": run.state,
        "state_label": _label(_STATES, run.state),
        "workspace": _workspace(run.workspace),
        "at": float(run.updated_at),
        "files": len(result.get("files") or []),
        "model": model,
        "summary": summary,
        "children": [],
    }


def _tree(runs: list[Run]) -> list[_Node]:
    """Attach each run to its parent; an unknown parent is a root."""
    nodes = {run.run_id: _node(run) for run in runs}

    def attach(node: _Node, level: int, path: set[str]) -> None:
        if level >= _DEPTH:
            return
        for run in runs:
            if run.parent_run_id != node["id"]:
                continue
            child = nodes[run.run_id]
            if child["id"] in path:  # a cycle is a broken journal, not a tree
                continue
            node["children"].append(child)
            attach(child, level + 1, path | {str(child["id"])})

    roots: list[_Node] = []
    for run in runs:
        if run.parent_run_id not in nodes:
            roots.append(nodes[run.run_id])
            attach(roots[-1], 0, {run.run_id})
    return roots


async def setup(k: Any) -> None:
    runs_service = k.service("runs")

    def read() -> dict[str, object]:
        runs = runs_service.recent(limit=_LIMIT)
        return {
            "state": "ready",
            "note": _("runs: {n}").format(n=len(runs)) if runs else _("no runs yet"),
            "empty": _("no runs yet"),
            "labels": {"files": _("files")},
            "runs": _tree(runs),
        }

    async def act(name: str, value: object) -> None:
        raise ValueError(f"unknown action: {name}")

    k.panel(
        title=N_("Runs"),
        read=read,
        act=act,
        group="work",
        order=10,
        effect="local",
        ui="runs/runs.js",
        css="runs/runs.css",
    )
