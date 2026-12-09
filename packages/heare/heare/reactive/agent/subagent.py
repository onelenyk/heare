"""A bounded, read-only child of the same AgentLoop.

S-A: one scout/reviewer at a time. The child gets its own brief and a
read-only view of the same toolbox; it never sees the conversation and can
never write. The parent sees one compressed answer, not the child's log.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from heare.reactive.agent.contracts import AgentResult, Budget, TaskBrief
from heare.reactive.agent.loop import AgentLoop
from heare.reactive.agent.run_store import Run, RunStore

_READ_ONLY_NAMES = frozenset({"subagent", "scouts"})
_SECRET = re.compile(
    r"(^|[/\\])(\.ssh|\.aws|\.gnupg|\.env(?:\.[\w.-]+)?|id_rsa|id_ed25519|"
    r"Library/Keychains)([/\\]|$)|(^|[/\\])\.heare[/\\](machine|memory)([/\\]|$)",
    re.IGNORECASE,
)


class ReadOnlyTools:
    """A ``Tools`` view that exposes only calls whose effect is read."""

    def __init__(self, box: Any) -> None:
        self._box = box
        self.calls: list[str] = []

    def _names(self) -> set[str]:
        return {
            name for name in self._box.verbs()
            if name not in _READ_ONLY_NAMES and self._box.read_only(name)
        }

    def verbs(self):
        names = self._names()
        out = {}
        for name, (schema, run) in self._box.verbs().items():
            if name not in names:
                continue

            async def guarded(args: dict, _run=run) -> str:
                said = " ".join(str(args.get(key) or "") for key in
                                ("path", "cwd", "file", "target"))
                if _SECRET.search(said):
                    return "Failed: the scout may not read secrets or its own machine store."
                return await _run(args)

            out[name] = (schema, guarded)
        return out

    def acknowledging(self) -> set[str]:
        return self._box.acknowledging() & self._names()

    def read_only(self, name: str) -> bool:
        return name in self._names()

    def lookup(self, name: str) -> bool:
        return name in self._names()


async def run_child(
    settings: Any,
    box: Any,
    brief: TaskBrief,
    *,
    store: RunStore | None = None,
    run_id: str | None = None,
) -> AgentResult:
    """Run one brief, record its Run node, and return a compact result."""
    rid = run_id or f"{brief.role}-{time.time_ns()}"
    run = Run(run_id=rid, role=brief.role, parent_run_id=brief.parent_run_id,
              workspace=brief.workspace)
    if store is not None:
        store.start(run)
    tools = ReadOnlyTools(box)
    verbs = [schema for schema, _run in tools.verbs().values()]
    loop = AgentLoop(settings, tools=tools,
                     max_tool_steps=max(1, brief.budget.steps),
                     max_work_steps=max(1, brief.budget.steps))
    messages = [
        {"role": "system", "content": (
            f"You are a read-only {brief.role}. Inspect and report; do not change "
            "files and do not run mutating commands. Answer briefly with the "
            "facts the parent needs."
        )},
        {"role": "user", "content": brief.prompt()},
    ]
    text: list[str] = []
    try:
        async for event in loop.run(
            messages,
            verbs,
            thread_id=f"subagent:{rid}",
            session_id=f"subagent:{rid}",
            session_epoch=0,
            handoff_summary="",
            pinned_invariants=[],
        ):
            if event.get("type") == "delta":
                text.append(str(event.get("text") or ""))
        result = AgentResult(
            role=brief.role,
            status="done",
            summary="".join(text).strip() or "The scout found nothing to report.",
        )
    except Exception as exc:  # noqa: BLE001 — a child failure is a result, not a crash
        result = AgentResult(role=brief.role, status="failed", summary=f"Failed: {exc}")
    if store is not None:
        store.finish(rid, result.status, result.to_dict())
    return result


async def run_children(
    settings: Any,
    box: Any,
    briefs: list[str],
    *,
    role: str = "scout",
    parent_run_id: str = "",
    store: RunStore | None = None,
    max_steps: int = 6,
) -> list[AgentResult]:
    """Run a bounded fan-out of two or three read-only children."""
    goals = [str(goal).strip() for goal in briefs if str(goal).strip()]
    if not 2 <= len(goals) <= 3:
        raise ValueError("fan-out takes two or three briefs")
    tasks = [
        run_child(
            settings, box,
            TaskBrief(role=role, goal=goal, parent_run_id=parent_run_id,
                      budget=Budget(steps=max_steps)),
            store=store,
        )
        for goal in goals
    ]
    return list(await asyncio.gather(*tasks))


async def run_read_only(
    settings: Any,
    box: Any,
    brief: str,
    *,
    role: str = "scout",
    max_steps: int = 6,
) -> str:
    """Run one read-only child and return only its answer."""
    result = await run_child(
        settings, box,
        TaskBrief(role=role, goal=brief, budget=Budget(steps=max_steps)),
    )
    return result.summary
