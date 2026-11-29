"""Delegation: an orchestrator agent farms a subtask out to an isolated sub-agent.

A sub-agent is the *same* ProactiveAgent, just born with a narrower goal and a
private capsule directory. It works on a snapshot copy of the parent's
workspace, returns one result, and shares nothing mutable with the parent
except that result — snapshot -> work -> merge, like git pull/push.

Pure coordination lives here (runtime layer); the agent is still core's.
"""

from __future__ import annotations

import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from sasori.core.proactive import ProactiveAgent
from sasori.sandbox.dev_sandbox import DevSandboxEnv, _offline_dev_planner

if TYPE_CHECKING:
    from sasori.runtime.graph import LangGraphAgentRunner


@dataclass
class SubagentResult:
    """What one delegated subtask produced."""

    subtask: str
    ok: bool
    result: str
    steps: int
    subagent_id: str
    changed_files: dict[str, str] = field(default_factory=dict)


def _copy_workspace(src: Path, dst: Path) -> None:
    """Copy a workspace tree into dst, skipping __pycache__ and dotfiles."""
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    if not src.is_dir():
        return
    for p in sorted(src.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts or p.name.startswith("."):
            continue
        rel = p.relative_to(src)
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target)


def _snapshot(ws: Path) -> dict[str, str]:
    """Capture workspace content (relative path -> text) in memory."""
    snap: dict[str, str] = {}
    if not ws.is_dir():
        return snap
    for p in sorted(ws.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts or p.name.startswith("."):
            continue
        try:
            snap[str(p.relative_to(ws))] = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return snap


async def run_subagent(
    *,
    parent: ProactiveAgent,
    graph_runner: "LangGraphAgentRunner",
    subtask: str,
    workspace_dir: Path,
    scratch_root: Path,
    max_steps: int = 8,
    fallback_planner=None,
) -> SubagentResult:
    """Run one delegated subtask in an isolated sub-agent and return its result.

    The sub-agent gets its own capsule (soul, memory, graph thread) but shares
    the parent's OpenRouter client, so it thinks with the same live brain.
    Its workspace starts as a copy of the parent's; only changed files flow back.
    """
    planner = fallback_planner or _offline_dev_planner
    subagent_id = f"sub-{uuid.uuid4().hex[:8]}"
    capsule_dir = scratch_root / "subagents" / subagent_id
    isolated_ws = scratch_root / "subagents" / subagent_id / "workspace"
    _copy_workspace(workspace_dir, isolated_ws)

    sub_env = DevSandboxEnv(isolated_ws, scenario_id="free_life", preserve_existing=True)
    sub_env.max_ticks = 0
    sub_agent = ProactiveAgent(
        f"Sasori-Sub-{subagent_id}",
        capsule_dir,
        persona=parent.persona,
        personal_goal=subtask,
        client=parent.client,
        state_store=parent.state_store,
    )
    before = _snapshot(isolated_ws)
    last_result = ""
    steps = 0
    try:
        for _ in range(max_steps):
            steps += 1
            res = await graph_runner.step(
                sub_agent,
                sub_env,
                thread_id=f"delegate:{subagent_id}",
                fallback_planner=planner,
            )
            last_result = str(res.get("result", ""))
            if res.get("done"):
                break

        after = _snapshot(isolated_ws)
        changed = {k: v for k, v in after.items() if before.get(k) != v}
        for k in after.keys() - before.keys():
            changed[k] = after[k]
        ok = bool(res.get("ok", True)) or bool(sub_env.tests_passed)
        return SubagentResult(
            subtask=subtask,
            ok=ok,
            result=last_result[:800],
            steps=steps,
            subagent_id=subagent_id,
            changed_files=changed,
        )
    finally:
        # The runner is shared with the parent — never close it here.
        sub_agent.close()


def format_subagent_result(r: SubagentResult) -> str:
    """Human/LLM-readable summary of a delegated result."""
    changed = ", ".join(r.changed_files.keys()) if r.changed_files else "(no files changed)"
    return (
        f"[{r.subagent_id}] {'OK' if r.ok else 'FAIL'} in {r.steps} steps\n"
        f"subtask: {r.subtask}\n"
        f"changed: {changed}\n"
        f"result: {r.result}"
    )
