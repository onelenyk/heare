"""Live metrics for the M4/M5 worker levels.

M4: five seeded repos, one writable worker each; a row is a success only
when its patch applies to the source tree and the tests pass after applying.
M5: three independent fixes in one repo, run first one-at-a-time and then
as a fan-out; reports wall-clock speedup and token ratio.

Run with a configured provider (costs real tokens):

    uv run python tests/eval/worker_metrics.py
"""

from __future__ import annotations

import argparse
import asyncio
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from functools import partial
from pathlib import Path
from typing import Any, Callable

from heare import native_hands
from heare.config import Settings
from heare.native_hands import run_direct_skill
from heare.reactive.agent.contracts import AgentResult, Budget, TaskBrief
from heare.reactive.agent.subagent import run_worker, run_workers

_PY = f"{shlex.quote(sys.executable)} -m pytest -q"
_TOOLS = (
    "read_file", "write_file", "edit_file", "apply_patch", "glob", "grep",
    "list_dir", "git_diff", "run", "verify",
)
_READ = frozenset({"read_file", "glob", "grep", "list_dir", "git_diff"})
_SCHEMAS = {
    skill["name"]: {
        "type": "function",
        "function": {
            "name": skill["name"],
            "description": skill.get("about", ""),
            "parameters": skill["params"],
        },
    }
    for skill in native_hands._NATIVE_SKILLS
    if skill["name"] in _TOOLS
}


def _clear(repo: Path) -> None:
    for name in ("__pycache__", ".pytest_cache"):
        for cache in repo.rglob(name):
            shutil.rmtree(cache, ignore_errors=True)


def _git(repo: Path, *args: str, inp: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True,
        input=inp, timeout=60,
    )


def _seed(files: dict[str, str]) -> Path:
    root = Path(tempfile.mkdtemp(prefix="heare-metric-"))
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "metric@heare.local")
    _git(root, "config", "user.name", "heare metric")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "seed")
    return root


class WorkerBox:
    """Unjailed native tools; ``WorkspaceTools`` provides the worktree jail."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def _call(self, name: str, args: dict[str, Any]) -> str:
        self.calls.append(name)
        prepared = dict(args)
        if name in ("run", "verify"):
            cwd = Path(str(prepared.get("cwd") or "."))
            if cwd.exists():
                _clear(cwd)
        _ok, output = await run_direct_skill(prepared, name)
        return output

    def verbs(self) -> dict[str, tuple[dict, Callable[[dict], Any]]]:
        return {name: (_SCHEMAS[name], partial(self._call, name)) for name in _TOOLS}

    def acknowledging(self) -> set[str]:
        return set(_TOOLS)

    def read_only(self, name: str) -> bool:
        return name in _READ

    def lookup(self, name: str) -> bool:
        return name in _TOOLS


def _patch(result: AgentResult) -> str:
    return next((str(item) for item in result.artifacts if str(item).strip()), "")


def _solved(repo: Path, patch: str, tests: str = _PY) -> tuple[bool, str]:
    if not patch.strip():
        return False, "no patch"
    check = _git(repo, "apply", "--check", "-", inp=patch)
    if check.returncode != 0:
        return False, f"apply: {check.stderr.strip()[:200]}"
    apply = _git(repo, "apply", "-", inp=patch)
    if apply.returncode != 0:
        return False, f"apply: {apply.stderr.strip()[:200]}"
    _clear(repo)
    proc = subprocess.run(
        shlex.split(tests), cwd=repo, capture_output=True, text=True, timeout=120,
    )
    return proc.returncode == 0, (proc.stdout + proc.stderr)[-300:]


_M4: list[tuple[str, dict[str, str], str]] = [
    (
        "bug",
        {
            "calc.py": "def add(a, b):\n    return a - b\n",
            "test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        },
        "Fix the failing test in calc.py. Run the tests before answering.",
    ),
    (
        "test_repair",
        {
            "calc.py": "def add(a, b):\n    return a + b\n",
            "test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 6\n",
        },
        "Repair the wrong test expectation. Do not change calc.py. Run the tests.",
    ),
    (
        "feature",
        {
            "calc.py": "def add(a, b):\n    return a + b\n",
            "test_calc.py": "from calc import multiply\n\ndef test_multiply():\n    assert multiply(2, 3) == 6\n",
        },
        "Add the missing multiply(a, b) function. Run the tests.",
    ),
    (
        "bug2",
        {
            "mathx.py": "def double(x):\n    return x + x + 1\n",
            "test_mathx.py": "from mathx import double\n\ndef test_double():\n    assert double(5) == 10\n",
        },
        "Fix the failing test in mathx.py. Run the tests.",
    ),
    (
        "feature2",
        {
            "mathx.py": "def double(x):\n    return x + x\n",
            "test_mathx.py": "from mathx import square\n\ndef test_square():\n    assert square(4) == 16\n",
        },
        "Add the missing square(x) function. Run the tests.",
    ),
]


async def m4(settings: Settings, box: WorkerBox) -> int:
    print("\nM4: one worker, five seeded repositories")
    print(f"{'task':14} {'status':8} {'patch':7} {'tests':7} {'tokens':>8} {'sec':>6}")
    passed = 0
    for name, files, goal in _M4:
        repo = _seed(files)
        started = time.monotonic()
        result = await run_worker(
            settings, box,
            TaskBrief(
                role="worker", goal=goal,
                scope=list(files), acceptance=["the repository tests pass"],
                budget=Budget(steps=8),
            ),
            str(repo),
        )
        elapsed = time.monotonic() - started
        patch = _patch(result)
        ok, detail = _solved(repo, patch)
        passed += int(ok)
        tokens = int(result.usage.get("input", 0)) + int(result.usage.get("output", 0))
        print(
            f"{name:14} {result.status:8} {str(bool(patch)):7} {str(ok):7} "
            f"{tokens:8} {elapsed:6.1f}",
        )
        if result.status != "done":
            print("  summary:", result.summary[:500])
        if not ok:
            print(f"  {detail}")
        shutil.rmtree(repo, ignore_errors=True)
    print(f"M4: {passed}/5 patches apply and pass tests")
    return passed


_M5 = {
    "a.py": "def add(a, b):\n    return a - b\n",
    "test_a.py": "from a import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
    "b.py": "def mul(a, b):\n    return a + b\n",
    "test_b.py": "from b import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n",
    "c.py": "def sub(a, b):\n    return a + b\n",
    "test_c.py": "from c import sub\n\ndef test_sub():\n    assert sub(5, 2) == 3\n",
}
_M5_GOALS = [
    ("a.py", "Fix a.py so test_a.py passes; leave b.py and c.py unchanged."),
    ("b.py", "Fix b.py so test_b.py passes; leave a.py and c.py unchanged."),
    ("c.py", "Fix c.py so test_c.py passes; leave a.py and b.py unchanged."),
]


async def m5(settings: Settings, box: WorkerBox) -> int:
    print("\nM5: three independent fixes, serial vs fan-out")
    repo = _seed(_M5)
    serial_results: list[AgentResult] = []
    serial_started = time.monotonic()
    for filename, goal in _M5_GOALS:
        serial_results.append(await run_worker(
            settings, box,
            TaskBrief(role="worker", goal=goal, scope=[filename],
                      acceptance=[f"{_PY} {filename.replace('.py', '')}"],
                      budget=Budget(steps=8)),
            str(repo),
        ))
    serial_seconds = time.monotonic() - serial_started
    parallel_repo = _seed(_M5)
    parallel_started = time.monotonic()
    parallel_results = await run_workers(
        settings, box, [goal for _, goal in _M5_GOALS], str(parallel_repo), max_steps=8,
    )
    parallel_seconds = time.monotonic() - parallel_started
    serial_tokens = sum(sum(result.usage.get(k, 0) for k in ("input", "output"))
                        for result in serial_results)
    parallel_tokens = sum(sum(result.usage.get(k, 0) for k in ("input", "output"))
                          for result in parallel_results)
    speedup = serial_seconds / parallel_seconds if parallel_seconds else 0.0
    token_ratio = parallel_tokens / serial_tokens if serial_tokens else 0.0
    serial_ok = sum(
        _solved(repo, _patch(result), f"{_PY} test_{filename[:-3]}.py")[0]
        for (filename, _), result in zip(_M5_GOALS, serial_results)
    )
    parallel_ok = sum(
        _solved(parallel_repo, _patch(result), f"{_PY} test_{filename[:-3]}.py")[0]
        for (filename, _), result in zip(_M5_GOALS, parallel_results)
    )
    print(f"serial:   {serial_seconds:6.1f}s  {serial_tokens:8} tokens  {serial_ok}/3 patches")
    print(f"fan-out:  {parallel_seconds:6.1f}s  {parallel_tokens:8} tokens  {parallel_ok}/3 patches")
    print(f"speedup:  {speedup:.2f}x  (target >= 1.50x)")
    print(f"tokens:   {token_ratio:.2f}x of serial  (target <= 1.50x)")
    shutil.rmtree(repo, ignore_errors=True)
    shutil.rmtree(parallel_repo, ignore_errors=True)
    return 1 if speedup >= 1.5 and token_ratio <= 1.5 else 0


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--m4-only", action="store_true")
    parser.add_argument("--m5-only", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    box = WorkerBox()
    checks: list[bool] = []
    if not args.m5_only:
        checks.append(await m4(settings, box) == 5)
    if not args.m4_only:
        checks.append(bool(await m5(settings, box)))
    return 0 if all(checks) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
