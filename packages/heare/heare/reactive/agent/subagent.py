"""Bounded children of the same AgentLoop: read-only scouts and workers.

A scout or reviewer gets the read-only verbs of the same toolbox and never
writes. A worker gets the file and coding verbs, in a disposable git worktree,
and may run commands only after the person approved the worker launch; a write
or command outside the worktree asks again. The parent sees one compressed
answer (and, from a worker, its patch), not the child's log.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from heare.core.forms import restricted
from heare.reactive.agent.contracts import AgentResult, Budget, TaskBrief
from heare.reactive.agent.jail import (
    OutsideJail,
    PATH_KEYS,
    default_key,
    inside,
    resolve,
    root_args,
)
from heare.reactive.agent.llm import role_llm, resolve_llm
from heare.reactive.agent.loop import AgentLoop
from heare.reactive.agent.omp import OmpWorker
from heare.reactive.agent.run_store import TERMINAL, Run, RunStore
from heare.reactive.agent.run_tree import forget, register

_READ_ONLY_NAMES = frozenset({"subagent", "scouts", "reviewers", "worker", "workers"})
# What a worker may call: the coding skills of the machine, plus read-only
# research. Body skills arrive as mcp__<part>__<skill>, so the skill name is
# what the lists below match.
_CODING_SKILLS = frozenset({
    "read_file", "list_dir", "grep", "glob",
    "write_file", "edit_file", "apply_patch", "git_diff", "run", "verify",
})
_BUILTIN_OK = frozenset({"plans", "session_search", "web_fetch", "web_search"})
_WRITE_SKILLS = frozenset({"write_file", "edit_file", "apply_patch"})
_EXEC_SKILLS = frozenset({"run", "verify"})
_BEAT_S = 30.0
_NOISE = re.compile(
    r"(^|/)(__pycache__|node_modules|\.venv|venv|\.git|\.mypy_cache|"
    r"\.pytest_cache|\.ruff_cache|\.idea)(/|$)|\.(?:pyc|pyo|so|dylib)$"
)


def _identity(settings: Any, provider: str | None, model: str | None) -> dict[str, str]:
    try:
        cfg = resolve_llm(settings, provider, model)
        return {"provider": cfg.provider, "model": cfg.model}
    except Exception:  # noqa: BLE001 — an identity is evidence, not a gate
        return {}


def _settled(results: list[Any], role: str) -> list[AgentResult]:
    """A stopped branch is a result; a broken one does not fail the wave."""
    out: list[AgentResult] = []
    for result in results:
        if isinstance(result, asyncio.CancelledError):
            out.append(AgentResult(role=role, status="stopped", summary="Stopped."))
        elif isinstance(result, BaseException):
            out.append(AgentResult(role=role, status="failed", summary=f"Failed: {result}"))
        else:
            out.append(result)
    return out


def _skill(name: str) -> str:
    """``mcp__native_hands__run`` and ``run`` are the same skill here."""
    return name.rsplit("__", 1)[-1] if name.startswith("mcp__") else name


# The same two spawn tools the main loop offers, described here because the
# agent part may not import the tools part. The model sees one contract.
_SPAWN_SCHEMAS = {
    "subagent": {
        "type": "function",
        "function": {
            "name": "subagent",
            "description": (
                "Send one more read-only scout or reviewer to inspect a small "
                "independent question and return a short answer."
            ),
            "parameters": {
                "type": "object",
                "required": ["brief"],
                "properties": {
                    "brief": {"type": "string", "description": "Exactly what to find out."},
                    "role": {"type": "string", "enum": ["scout", "reviewer"]},
                },
            },
        },
    },
    "scouts": {
        "type": "function",
        "function": {
            "name": "scouts",
            "description": (
                "Run two or three independent read-only scouts in parallel and "
                "return their short answers."
            ),
            "parameters": {
                "type": "object",
                "required": ["briefs"],
                "properties": {
                    "briefs": {"type": "array", "minItems": 2, "maxItems": 3,
                               "items": {"type": "string"}},
                    "role": {"type": "string", "enum": ["scout", "reviewer"]},
                },
            },
        },
    },
}


class ReadOnlyTools:
    """A ``Tools`` view that exposes only calls whose effect is read."""

    _SPAWN = frozenset({"subagent", "scouts"})

    def __init__(self, box: Any, *,
                 spawn: Callable[[list[str], str], Awaitable[str]] | None = None,
                 root: Any = "") -> None:
        self._box = box
        self._spawn = spawn
        self._root = Path(root).resolve() if str(root or "").strip() else None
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

            async def guarded(args: dict, _run=run, _name=name) -> str:
                said = " ".join(str(args.get(key) or "") for key in
                                ("path", "cwd", "file", "target", "command"))
                if restricted(said):
                    return "Failed: the scout may not read secrets or its own machine store."
                if self._root is not None:
                    try:
                        args = root_args(self._root, args, _skill(_name))
                    except OutsideJail:
                        return ("Failed: the scout may not read outside "
                                "the repository of this task.")
                return await _run(args)

            out[name] = (schema, guarded)
        if self._spawn is not None:
            out.update(self._spawn_tools())
        return out

    def _spawn_tools(self) -> dict[str, tuple[dict, Callable[[dict], Awaitable[str]]]]:
        schemas = {name: _SPAWN_SCHEMAS[name] for name in self._SPAWN}

        async def one(args: dict) -> str:
            brief = str(args.get("brief") or args.get("task") or "").strip()
            role = str(args.get("role") or "scout").strip().lower()
            if not brief or role not in ("scout", "reviewer"):
                return "Failed: give a brief and a scout or reviewer role."
            return await self._spawn([brief], role)

        async def many(args: dict) -> str:
            raw = args.get("briefs")
            briefs = [str(item).strip() for item in raw] if isinstance(raw, list) else []
            role = str(args.get("role") or "scout").strip().lower()
            if not 2 <= len(briefs) <= 3 or role not in ("scout", "reviewer"):
                return "Failed: give two or three briefs and a read-only role."
            return await self._spawn(briefs, role)

        handlers = {"subagent": one, "scouts": many}
        return {name: (schemas[name], handlers[name])
                for name in schemas if name in handlers}

    def _all_names(self) -> set[str]:
        names = self._names()
        if self._spawn is not None:
            names |= self._SPAWN & set(_SPAWN_SCHEMAS)
        return names

    def acknowledging(self) -> set[str]:
        return self._box.acknowledging() & self._all_names()

    def read_only(self, name: str) -> bool:
        return name in self._all_names()

    def lookup(self, name: str) -> bool:
        return name in self._all_names()


class _Lease:
    """Keep a child run's lease fresh: one cheap check per stream event."""

    def __init__(self, store: RunStore | None, run_id: str) -> None:
        self._store = store
        self._run_id = run_id
        self._last = time.monotonic()

    def tick(self) -> None:
        if self._store is None:
            return
        now = time.monotonic()
        if now - self._last >= _BEAT_S:
            self._store.heartbeat(self._run_id)
            self._last = now


async def run_child(
    settings: Any,
    box: Any,
    brief: TaskBrief,
    *,
    store: RunStore | None = None,
    run_id: str | None = None,
    approval_gate: Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str]]] | None = None,
    depth: int = 1,
    root_run_id: str = "",
) -> AgentResult:
    """Run one brief, record its Run node, and return a compact result."""
    rid = run_id or f"{brief.role}-{time.time_ns()}"
    root = root_run_id or brief.root_run_id or brief.parent_run_id or rid
    fingerprint = hashlib.sha256(
        f"{brief.role}|{brief.goal}|{brief.workspace}|{'|'.join(brief.scope)}".encode()
    ).hexdigest()[:16]
    if store is not None:
        prior = store.find(root, fingerprint)
        if prior is not None:
            if prior.state in TERMINAL and prior.result:
                return AgentResult.from_dict(prior.result)
            return AgentResult(role=brief.role, status="partial",
                               summary=f"That question is already running: {prior.run_id}.")
        store.ensure_root(root)
        if not store.reserve(root, brief.budget.steps):
            return AgentResult(role=brief.role, status="failed",
                               summary="Failed: the run budget is spent.")
    provider, model = role_llm(settings, brief.role)
    run = Run(run_id=rid, role=brief.role, parent_run_id=brief.parent_run_id,
              root_run_id=root, depth=depth, fingerprint=fingerprint,
              workspace=brief.workspace,
              model_identity=_identity(settings, provider, model))
    if store is not None:
        store.start(run)
    async def spawn(briefs: list[str], role: str) -> str:
        if depth >= 2:
            return "Failed: a nested scout may not spawn another one."
        share = max(1, brief.budget.steps // 2)
        if len(briefs) == 1:
            child = await run_child(
                settings, box,
                TaskBrief(role=role, goal=briefs[0], parent_run_id=rid,
                          root_run_id=root, depth=depth + 1, root=brief.root,
                          budget=Budget(steps=share)),
                store=store, approval_gate=approval_gate,
                depth=depth + 1, root_run_id=root,
            )
            return child.summary
        children = await run_children(
            settings, box, briefs, role=role, parent_run_id=rid,
            store=store, max_steps=share, approval_gate=approval_gate,
            depth=depth + 1, root_run_id=root, root=brief.root,
        )
        return "\n\n".join(child.summary for child in children)

    tools = ReadOnlyTools(box, spawn=spawn if depth < 2 else None, root=brief.root)
    verbs = [schema for schema, _run in tools.verbs().values()]
    loop = AgentLoop(settings, tools=tools, provider=provider, model=model,
                     max_cost=float(getattr(settings, f"{brief.role}_cost_cap", 0.0) or 0.0),
                     max_tool_steps=max(1, brief.budget.steps),
                     max_work_steps=max(1, brief.budget.steps),
                     approval_gate=approval_gate)
    may_spawn = (" You may send one or two more read-only scouts if a small "
                 "independent question needs it; they cannot write." if depth < 2 else "")
    messages = [
        {"role": "system", "content": (
            f"You are a read-only {brief.role}. Inspect and report; do not change "
            "files and do not run mutating commands. Answer briefly with the "
            f"facts the parent needs.{may_spawn}"
        )},
        {"role": "user", "content": brief.prompt()},
    ]

    async def _run() -> AgentResult:
        text: list[str] = []
        usage = {"input": 0, "output": 0, "cost": 0.0}
        lease = _Lease(store, rid)
        result = AgentResult(role=brief.role, status="failed",
                             summary="Failed: the child did not finish.")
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
                lease.tick()
                if event.get("type") == "delta":
                    text.append(str(event.get("text") or ""))
                elif event.get("type") == "usage":
                    usage["input"] += int(event.get("input_tokens") or 0)
                    usage["output"] += int(event.get("output_tokens") or 0)
                    if event.get("cost_usd") is not None:
                        usage["cost"] += float(event.get("cost_usd") or 0.0)
            result = AgentResult(
                role=brief.role,
                status="done",
                summary="".join(text).strip() or "The scout found nothing to report.",
                usage=usage,
            )
        except asyncio.CancelledError:
            result = AgentResult(role=brief.role, status="stopped",
                                 summary="Stopped before the child finished.")
        except Exception as exc:  # noqa: BLE001 — a child failure is a result, not a crash
            result = AgentResult(role=brief.role, status="failed", summary=f"Failed: {exc}")
        finally:
            if store is not None:
                store.finish(rid, result.status, result.to_dict())
        return result

    task = asyncio.create_task(_run())
    register(rid, task)
    try:
        return await task
    except asyncio.CancelledError:
        task.cancel()
        raise
    finally:
        forget(rid)


async def run_children(
    settings: Any,
    box: Any,
    briefs: list[str],
    *,
    role: str = "scout",
    parent_run_id: str = "",
    store: RunStore | None = None,
    max_steps: int = 6,
    approval_gate: Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str]]] | None = None,
    depth: int = 1,
    root_run_id: str = "",
    root: str = "",
) -> list[AgentResult]:
    """Run a bounded fan-out of two or three read-only children."""
    goals = [str(goal).strip() for goal in briefs if str(goal).strip()]
    if not 2 <= len(goals) <= 3:
        raise ValueError("fan-out takes two or three briefs")
    tasks = [
        run_child(
            settings, box,
            TaskBrief(role=role, goal=goal, parent_run_id=parent_run_id,
                      root_run_id=root_run_id, depth=depth, root=root,
                      budget=Budget(steps=max_steps)),
            store=store, approval_gate=approval_gate,
            depth=depth, root_run_id=root_run_id,
        )
        for goal in goals
    ]
    return _settled(list(await asyncio.gather(*tasks, return_exceptions=True)), role)


async def run_workers(
    settings: Any,
    box: Any,
    briefs: list[str],
    repo: str,
    *,
    parent_run_id: str = "",
    store: RunStore | None = None,
    max_steps: int = 12,
    approval_gate: Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str]]] | None = None,
    ask: Callable[[str], Awaitable[dict | None]] | None = None,
    steer: asyncio.Queue[str] | None = None,
    follow_up: asyncio.Queue[str] | None = None,
    depth: int = 1,
    root_run_id: str = "",
    root: str = "",
) -> list[AgentResult]:
    """Run a bounded fan-out of two or three writable workers in separate worktrees."""
    goals = [str(goal).strip() for goal in briefs if str(goal).strip()]
    if not 2 <= len(goals) <= 3:
        raise ValueError("worker fan-out takes two or three briefs")
    tasks = [
        run_worker(
            settings, box,
            TaskBrief(role="worker", goal=goal, parent_run_id=parent_run_id,
                      root_run_id=root_run_id, depth=depth, root=root or repo,
                      workspace="worktree", budget=Budget(steps=max_steps)),
            repo, store=store, approval_gate=approval_gate,
            ask=ask, steer=steer, follow_up=follow_up,
            depth=depth, root_run_id=root_run_id,
        )
        for goal in goals
    ]
    return _settled(list(await asyncio.gather(*tasks, return_exceptions=True)), "worker")


async def run_read_only(
    settings: Any,
    box: Any,
    brief: str,
    *,
    role: str = "scout",
    max_steps: int = 6,
    root: str = "",
) -> str:
    """Run one read-only child and return only its answer."""
    result = await run_child(
        settings, box,
        TaskBrief(role=role, goal=brief, root=root, budget=Budget(steps=max_steps)),
    )
    return result.summary


class WorkspaceTools:
    """The worker's coding tools: free inside its worktree, asked outside."""

    def __init__(self, box: Any, root: Any, *,
                 approve: Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str]]]
                 | None = None) -> None:
        self._box = box
        self._root = Path(root).resolve()
        self._approve = approve

    def _names(self) -> set[str]:
        """Coding skills, plus the read-only research tools."""
        names = set()
        for name in self._box.verbs():
            skill = _skill(name)
            if skill in _CODING_SKILLS or name in _BUILTIN_OK:
                names.add(name)
        return names

    def verbs(self):
        names = self._names()
        out = {}
        for name, (schema, run) in self._box.verbs().items():
            if name not in names:
                continue
            skill = _skill(name)

            async def guarded(args: dict, _run=run, _name=name, _skill=skill) -> str:
                args = dict(args)
                where = default_key(_skill)
                if where and not any(args.get(arg) for arg in PATH_KEYS):
                    args[where] = str(self._root)
                for key in PATH_KEYS:
                    if key in args and args[key]:
                        if restricted(str(args[key])):
                            return "Failed: the worker may not touch secrets or the machine store."
                        args[key] = str(resolve(self._root, args[key]))
                outside = [
                    key for key in PATH_KEYS
                    if key in args and args[key] and not inside(self._root, Path(str(args[key])))
                ]
                if outside:
                    if _skill in _WRITE_SKILLS or _skill in _EXEC_SKILLS:
                        if self._approve is None:
                            return ("Failed: this action is outside the worktree "
                                    "and no one can allow it.")
                        allowed, _why = await self._approve(_name, args)
                        if not allowed:
                            return "Failed: the person did not allow this action."
                    else:
                        return "Failed: reading outside the worktree is refused."
                try:
                    return await _run(args)
                except Exception as exc:  # noqa: BLE001 — a worker's tool failure is a result
                    return f"Failed: {exc}"

            out[name] = (schema, guarded)
        return out

    def acknowledging(self) -> set[str]:
        return self._box.acknowledging() & self._names()

    def gate_required(self, name: str) -> bool:
        # The spawn is approved once; paths outside the worktree ask in the
        # handler, where the arguments are known.
        return False

    def read_only(self, name: str) -> bool:
        return False

    def lookup(self, name: str) -> bool:
        return name in self._names()


# A git call a worker makes: a terminal's world, never the service's own keys,
# and no hooks — a worker can write the shared .git, and its commit must not
# run that code.
_GIT_ENV = ("HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "TERM",
            "PATH", "SHELL", "SSH_AUTH_SOCK")


def _git_env() -> dict[str, str]:
    env = {name: os.environ[name] for name in _GIT_ENV if name in os.environ}
    env.setdefault("HOME", str(Path.home()))
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"})
    return env


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), "-c", "core.hooksPath=/dev/null",
         "-c", "core.fsmonitor=false", *args],
        capture_output=True, text=True, timeout=30, env=_git_env())


def repo_path(repo: str) -> Path:
    """The one repo a worker may enter, as git itself names it.

    A folder that does not exist, a plain folder, the filesystem root and the
    home folder are refused: the person asked to work on a project, and a
    worker rooted at ``/`` or ``~`` would only put every file at risk.
    """
    raw = str(repo or "").strip()
    if not raw:
        raise ValueError("no repository")
    path = Path(raw).expanduser()
    if not path.is_dir():
        raise ValueError(f"no such folder: {path}")
    root = path.resolve()
    if root == Path(root.anchor) or root == Path.home().resolve():
        raise ValueError(f"refusing the whole folder {root}: name a project")
    try:
        toplevel = _git(root, "rev-parse", "--show-toplevel")
    except OSError as exc:
        raise ValueError(f"could not read {root}: {exc}") from exc
    if toplevel.returncode != 0 or not toplevel.stdout.strip():
        raise ValueError(f"not a git work tree: {root}")
    return Path(toplevel.stdout.strip()).resolve()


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


def _worker_executor(settings: Any) -> str:
    """Which executor writes the worker's code: native (AgentLoop) or omp."""
    return str(getattr(settings, "worker_executor", "") or "native").strip().lower()


async def _lease_pump(lease: "_Lease") -> None:
    """Keep a live drive's lease fresh while it waits on omp."""
    while True:
        await asyncio.sleep(1.0)
        lease.tick()


async def _pump_control(worker: OmpWorker, steer: asyncio.Queue[str] | None,
                        follow_up: asyncio.Queue[str] | None) -> None:
    """Forward steer and follow-up to the live omp worker while it runs."""
    while True:
        if steer is not None:
            try:
                while True:
                    worker.steer(steer.get_nowait())
            except asyncio.QueueEmpty:
                pass
        if follow_up is not None:
            try:
                while True:
                    worker.follow_up(follow_up.get_nowait())
            except asyncio.QueueEmpty:
                pass
        await asyncio.sleep(0.05)


async def run_worker(
    settings: Any,
    box: Any,
    brief: TaskBrief,
    repo: str,
    *,
    store: RunStore | None = None,
    run_id: str | None = None,
    approval_gate: Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str]]] | None = None,
    ask: Callable[[str], Awaitable[dict | None]] | None = None,
    steer: asyncio.Queue[str] | None = None,
    follow_up: asyncio.Queue[str] | None = None,
    depth: int = 1,
    root_run_id: str = "",
) -> AgentResult:
    """Run one writable worker in a disposable git worktree, then hand back its patch."""
    rid = run_id or f"worker-{time.time_ns()}"
    tree_root = root_run_id or brief.root_run_id or brief.parent_run_id or rid
    if store is not None:
        store.ensure_root(tree_root)
        if not store.reserve(tree_root, brief.budget.steps):
            return AgentResult(role=brief.role, status="failed",
                               summary="Failed: the run budget is spent.")
    root = Path(tempfile.mkdtemp(prefix="heare-worker-"))
    worktree = root / "tree"
    provider, model = role_llm(settings, "worker")
    run = Run(run_id=rid, role=brief.role, parent_run_id=brief.parent_run_id,
              root_run_id=tree_root, depth=depth, workspace=f"worktree:{worktree}",
              model_identity=_identity(settings, provider, model))
    if store is not None:
        store.start(run)
    task = asyncio.current_task()
    if task is not None:
        register(rid, task)
    created = False
    try:
        source = repo_path(repo or brief.root)
        added = _git(source, "worktree", "add", "--detach", str(worktree), "HEAD")
        if added.returncode != 0:
            raise ValueError((added.stderr or added.stdout).strip() or "git worktree add failed")
        created = True
        text: list[str] = []
        usage = {"input": 0, "output": 0, "cost": 0.0}
        lease = _Lease(store, rid)
        if _worker_executor(settings) == "omp":
            cfg = resolve_llm(settings, provider, model)
            worker = OmpWorker(
                brief.prompt(), worktree,
                model=f"{cfg.provider}/{cfg.model}",
                key_name=f"{cfg.provider.upper()}_API_KEY",
                key=cfg.api_key,
                ui=True,
            )
            await worker.start()
            pump = asyncio.create_task(_lease_pump(lease))
            control = asyncio.create_task(_pump_control(worker, steer, follow_up))
            status: str | None = None
            try:
                async for event in worker.events():
                    kind = event.get("type")
                    if kind == "form":
                        data = await ask(event["html"]) if ask else None
                        if data is not None:
                            worker.answer_form(event["id"], data)
                        else:
                            worker.cancel_form(event["id"])
                    elif kind == "result":
                        status = str(event.get("status"))
                    elif kind == "settled":
                        break
            finally:
                pump.cancel()
                control.cancel()
                await asyncio.gather(pump, control, return_exceptions=True)
            if status != "completed":
                raise ValueError(f"omp worker ended: {status}")
            text = ["The omp worker finished the task."]
        else:
            tools = WorkspaceTools(box, worktree, approve=approval_gate)
            verbs = [schema for schema, _run in tools.verbs().values()]
            loop = AgentLoop(settings, tools=tools, provider=provider, model=model,
                             max_cost=float(getattr(settings, "worker_cost_cap", 0.0) or 0.0),
                             max_tool_steps=max(1, brief.budget.steps),
                             max_work_steps=max(1, brief.budget.steps),
                             approval_gate=approval_gate)
            messages = [
                {"role": "system", "content": (
                    "You are a worker in an isolated git worktree at "
                    f"{worktree}. Write, edit and run the project's checks there. "
                    "A write or command outside this worktree asks the person first. "
                    "Commit only your change and answer briefly."
                )},
                {"role": "user", "content": brief.prompt()},
            ]
            async for event in loop.run(
                messages, verbs,
                thread_id=f"worker:{rid}", session_id=f"worker:{rid}", session_epoch=0,
                handoff_summary="", pinned_invariants=[],
            ):
                lease.tick()
                if event.get("type") == "delta":
                    text.append(str(event.get("text") or ""))
                elif event.get("type") == "usage":
                    usage["input"] += int(event.get("input_tokens") or 0)
                    usage["output"] += int(event.get("output_tokens") or 0)
                    if event.get("cost_usd") is not None:
                        usage["cost"] += float(event.get("cost_usd") or 0.0)
        files = await asyncio.to_thread(_diff_files, worktree)
        patch = "".join(str(found.get("patch") or "") for found in files)
        commit = ""
        if files:
            paths = [str(found["file"]) for found in files]
            staged = _git(worktree, "add", "--", *paths)
            if staged.returncode == 0:
                made = _git(
                    worktree, "-c", "user.name=heare worker",
                    "-c", "user.email=worker@heare.invalid",
                    "commit", "-q", "-m", f"worker: {brief.goal[:72]}", "--", *paths,
                )
                if made.returncode == 0:
                    commit = _git(worktree, "rev-parse", "HEAD").stdout.strip()
        if commit:
            # Keep the SHA reachable for the review and the merge gate.
            _git(source, "update-ref", f"refs/heare/workers/{rid}", commit)
        result = AgentResult(
            role=brief.role,
            status="done",
            summary="".join(text).strip() or "The worker finished without a summary.",
            commit=commit,
            files=files,
            artifacts=[patch] if patch else [],
            usage=usage,
        )
    except asyncio.CancelledError:
        result = AgentResult(role=brief.role, status="stopped",
                             summary="Stopped before the worker finished.")
        raise
    except Exception as exc:  # noqa: BLE001 — a worker failure is a result
        result = AgentResult(role=brief.role, status="failed", summary=f"Failed: {exc}")
    finally:
        if created:
            _git(source, "worktree", "remove", "--force", str(worktree))
        shutil.rmtree(root, ignore_errors=True)
        forget(rid)
        if store is not None:
            store.finish(rid, result.status, result.to_dict())
    return result
