"""A bounded, read-only child of the same AgentLoop.

S-A: one scout/reviewer at a time. The child gets its own brief and a
read-only view of the same toolbox; it never sees the conversation and can
never write. The parent sees one compressed answer, not the child's log.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from heare.reactive.agent.contracts import AgentResult, Budget, TaskBrief
from heare.reactive.agent.loop import AgentLoop
from heare.reactive.agent.run_store import Run, RunStore

_READ_ONLY_NAMES = frozenset({"subagent", "scouts"})
_NOISE = re.compile(
    r"(^|/)(__pycache__|node_modules|\.venv|venv|\.git|\.mypy_cache|"
    r"\.pytest_cache|\.ruff_cache|\.idea)(/|$)|\\.(pyc|pyo|so|dylib)$"
)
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


async def run_workers(
    settings: Any,
    box: Any,
    briefs: list[str],
    repo: str,
    *,
    parent_run_id: str = "",
    store: RunStore | None = None,
    max_steps: int = 12,
) -> list[AgentResult]:
    """Run a bounded fan-out of two or three writable workers in separate worktrees."""
    goals = [str(goal).strip() for goal in briefs if str(goal).strip()]
    if not 2 <= len(goals) <= 3:
        raise ValueError("worker fan-out takes two or three briefs")
    tasks = [
        run_worker(
            settings, box,
            TaskBrief(role="worker", goal=goal, parent_run_id=parent_run_id,
                      workspace="worktree", budget=Budget(steps=max_steps)),
            repo, store=store,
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


class WorkspaceTools:
    """Writable native tools jailed to one worktree."""

    def __init__(self, box: Any, root: Any) -> None:
        self._box = box
        self._root = Path(root).resolve()

    def _resolve(self, raw: object) -> Path:
        text = str(raw or "").strip()
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = self._root / path
        path = path.resolve()
        if path != self._root and self._root not in path.parents:
            raise ValueError("path is outside the worker's worktree")
        return path

    def _names(self) -> set[str]:
        return {
            name for name in self._box.verbs()
            if name not in {"subagent", "scouts", "reviewers", "worker", "workers"}
        }

    def verbs(self):
        names = self._names()
        out = {}
        for name, (schema, run) in self._box.verbs().items():
            if name not in names:
                continue

            async def guarded(args: dict, _run=run, _name=name) -> str:
                args = dict(args)
                if _name in ("run", "verify", "apply_patch", "git_diff"):
                    args.setdefault("cwd", str(self._root))
                for key in ("path", "cwd", "file", "target"):
                    if key in args and args[key]:
                        try:
                            args[key] = str(self._resolve(args[key]))
                        except ValueError as exc:
                            return f"Failed: {exc}"
                try:
                    return await _run(args)
                except Exception as exc:  # noqa: BLE001 — a worker's tool failure is a result
                    return f"Failed: {exc}"

            out[name] = (schema, guarded)
        return out

    def acknowledging(self) -> set[str]:
        return self._box.acknowledging() & self._names()

    def read_only(self, name: str) -> bool:
        return False

    def lookup(self, name: str) -> bool:
        return name in self._names()


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=30)


def _diff_files(root: Path) -> list[dict[str, Any]]:
    files: dict[str, dict[str, Any]] = {}

    def collect(stat_args: tuple[str, ...], patch_args: tuple[str, ...]) -> None:
        stat = _git(root, *stat_args)
        if stat.returncode != 0:
            return
        for line in stat.stdout.splitlines():
            added, removed, path = (line.split("\t") + ["", "", ""])[:3]
            if not path or _NOISE.search(path):
                continue
            patch = _git(root, *patch_args, "--", path).stdout
            found = files.setdefault(path, {"file": path, "additions": 0,
                                            "deletions": 0, "patch": ""})
            found["additions"] += int(added) if added.isdigit() else 0
            found["deletions"] += int(removed) if removed.isdigit() else 0
            found["patch"] += patch

    collect(("diff", "--numstat", "--", ":/"), ("diff", "--"))
    collect(("diff", "--cached", "--numstat", "--", ":/"), ("diff", "--cached", "--"))
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "--", ":/")
    if untracked.returncode == 0:
        for path in untracked.stdout.splitlines():
            if not path or _NOISE.search(path):
                continue
            patch = _git(root, "diff", "--no-index", "--", "/dev/null", path).stdout
            files[path] = {"file": path, "additions": 0, "deletions": 0, "patch": patch}
    return list(files.values())


async def run_worker(
    settings: Any,
    box: Any,
    brief: TaskBrief,
    repo: str,
    *,
    store: RunStore | None = None,
    run_id: str | None = None,
) -> AgentResult:
    """Run one writable worker in a disposable git worktree, then hand back its patch."""
    rid = run_id or f"worker-{time.time_ns()}"
    root = Path(tempfile.mkdtemp(prefix="heare-worker-"))
    source = Path(repo).expanduser().resolve()
    worktree = root / "tree"
    run = Run(run_id=rid, role=brief.role, parent_run_id=brief.parent_run_id,
              workspace=f"worktree:{worktree}")
    if store is not None:
        store.start(run)
    created = False
    try:
        inside = _git(source, "rev-parse", "--is-inside-work-tree")
        if inside.returncode != 0:
            raise ValueError(f"not a git repository: {source}")
        added = _git(source, "worktree", "add", "--detach", str(worktree), "HEAD")
        if added.returncode != 0:
            raise ValueError((added.stderr or added.stdout).strip() or "git worktree add failed")
        created = True
        tools = WorkspaceTools(box, worktree)
        verbs = [schema for schema, _run in tools.verbs().values()]
        loop = AgentLoop(settings, tools=tools,
                         max_tool_steps=max(1, brief.budget.steps),
                         max_work_steps=max(1, brief.budget.steps))
        messages = [
            {"role": "system", "content": (
                "You are a worker in an isolated git worktree at "
                f"{worktree}. Make the change, run the project's check, and "
                "answer briefly. Use relative paths; do not touch paths outside "
                "this worktree."
            )},
            {"role": "user", "content": brief.prompt()},
        ]
        text: list[str] = []
        usage = {"input": 0, "output": 0, "cost": 0.0}
        async for event in loop.run(
            messages, verbs,
            thread_id=f"worker:{rid}", session_id=f"worker:{rid}", session_epoch=0,
            handoff_summary="", pinned_invariants=[],
        ):
            if event.get("type") == "delta":
                text.append(str(event.get("text") or ""))
            elif event.get("type") == "usage":
                usage["input"] += int(event.get("input_tokens") or 0)
                usage["output"] += int(event.get("output_tokens") or 0)
                if event.get("cost_usd") is not None:
                    usage["cost"] += float(event.get("cost_usd") or 0.0)
        files = await asyncio.to_thread(_diff_files, worktree)
        patch = "".join(str(found.get("patch") or "") for found in files)
        result = AgentResult(
            role=brief.role,
            status="done",
            summary="".join(text).strip() or "The worker finished without a summary.",
            files=files,
            artifacts=[patch] if patch else [],
            usage=usage,
        )
    except Exception as exc:  # noqa: BLE001 — a worker failure is a result
        result = AgentResult(role=brief.role, status="failed", summary=f"Failed: {exc}")
    if store is not None:
        store.finish(rid, result.status, result.to_dict())
    if created:
        _git(source, "worktree", "remove", "--force", str(worktree))
    shutil.rmtree(root, ignore_errors=True)
    return result
