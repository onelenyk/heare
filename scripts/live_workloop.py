#!/usr/bin/env python3
"""Live end-to-end gate C: the full WorkLoop drives one omp worker to a merge.

A real orchestrator model plans, spawns a background omp worker, waits on it,
and then the merge gate merges the worker's commit into ``release``. Unlike
``live_omp_worker.py`` (which calls ``run_worker`` directly), this drives the
whole ``WorkLoop`` from ``heare.reactive.agent.work``.

Live test: not part of ``make check`` (needs a key and the omp binary). Run:
    uv run python scripts/live_workloop.py --model deepseek/deepseek-v4-pro
"""

from __future__ import annotations

import argparse
import asyncio
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from heare.keys import get as get_key
from heare.reactive.agent.contracts import Budget, TaskBrief
from heare.reactive.agent.merge_queue import MergeGate
from heare.reactive.agent.work import WorkLoop

# Multi-file scenario: three real bugs across two modules plus a failing test.
#   math_ops.lcm    — returns a * b instead of a * b // gcd(a, b)
#   stats.median    — even-length median returns s[n // 2], not the mean
#   stats.variance  — divides by n instead of n - 1 (sample variance)
TASK = (
    "The asserts in test_all.py fail. Find and fix the bugs in math_ops.py "
    "and stats.py so all of them pass — run `python test_all.py` to confirm "
    "and iterate until it prints ok. Then stop."
)
CHECK = "python test_all.py"

_WORKER_SCHEMA = {
    "type": "function",
    "function": {
        "name": "worker",
        "description": (
            "Run one writable coding worker in a disposable git worktree and "
            "return its summary, commit and patch. The worker edits files and "
            "runs checks inside its worktree; the main tree is never changed."
        ),
        "parameters": {
            "type": "object",
            "required": ["brief", "repo"],
            "properties": {
                "brief": {"type": "string", "description": "The coding task."},
                "repo": {"type": "string", "description": "Git repository path."},
            },
        },
    },
}


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True
    )


def seed(repo: Path) -> None:
    """A repo with three real bugs across two files and a failing stdlib test."""
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "trunk")
    (repo / "math_ops.py").write_text(
        "def gcd(a, b):\n"
        "    while b:\n"
        "        a, b = b, a % b\n"
        "    return abs(a)\n"
        "\n"
        "\n"
        "def lcm(a, b):\n"
        '    """Least common multiple of a and b."""\n'
        "    return a * b\n"
    )
    (repo / "stats.py").write_text(
        "def mean(xs):\n"
        "    return sum(xs) / len(xs)\n"
        "\n"
        "\n"
        "def median(xs):\n"
        "    s = sorted(xs)\n"
        "    n = len(s)\n"
        "    if n % 2:\n"
        "        return s[n // 2]\n"
        "    return s[n // 2]\n"
        "\n"
        "\n"
        "def variance(xs):\n"
        '    """Sample variance (divide by n-1)."""\n'
        "    m = mean(xs)\n"
        "    return sum((x - m) ** 2 for x in xs) / len(xs)\n"
    )
    (repo / "test_all.py").write_text(
        "from math_ops import gcd, lcm\n"
        "from stats import mean, median, variance\n"
        "\n"
        "assert gcd(12, 18) == 6\n"
        "assert gcd(7, 13) == 1\n"
        "assert lcm(4, 6) == 12\n"
        "assert lcm(21, 6) == 42\n"
        "assert mean([1, 2, 3, 4]) == 2.5\n"
        "assert median([1, 2, 3, 4]) == 2.5\n"
        "assert median([3, 1, 2]) == 2\n"
        "assert median([7]) == 7\n"
        "assert abs(variance([1, 2, 3, 4]) - 5 / 3) < 1e-9\n"
        "print('ok')\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=Live", "-c", "user.email=live@heare.invalid",
         "commit", "-q", "-m", "seed")
    _git(repo, "branch", "release")


class _Box:
    """A minimal box for the orchestrator: it only needs the spawn verbs.

    The worker itself runs through omp, so this box supplies the ``worker``
    verb's schema (so the model knows to pass ``brief`` and ``repo``) and no
    real tools — the orchestrator never edits files or runs commands.
    """

    def verbs(self):
        async def unused(args: dict) -> str:
            return "not used by the orchestrator"

        return {"worker": (_WORKER_SCHEMA, unused)}

    def read_only(self, name: str) -> bool:
        return False

    def acknowledging(self) -> set[str]:
        return set()

    def lookup(self, name: str) -> bool:
        return name == "worker"


def orchestrator_goal() -> str:
    return (
        "The repository's tests fail. You never edit files or run commands "
        "yourself: delegate the fix to one worker. Give the worker this task: "
        f'"{TASK}". Call the `worker` tool with that brief and the repository '
        "path from your context, then call `wait` with the run id it returns. "
        "Finally report whether the worker fixed the tests and what it changed."
    )


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default="deepseek/deepseek-v4-pro",
                    help="model, e.g. deepseek/deepseek-v4-pro")
    ap.add_argument("--key-name", default="DEEPSEEK_API_KEY",
                    help="heare key name; must match the --model provider")
    args = ap.parse_args()

    key = get_key(args.key_name)
    if not key:
        print(f"[live] no key {args.key_name} — FAIL")
        return 1

    settings = SimpleNamespace(
        worker_executor="omp",
        deepseek_api_key=key,
        deepseek_model=args.model.split("/", 1)[-1],
    )

    with tempfile.TemporaryDirectory(prefix="heare-live-workloop-") as tmp:
        repo = Path(tmp) / "repo"
        seed(repo)
        brief = TaskBrief(
            role="orchestrator",
            goal=orchestrator_goal(),
            context=f"Repository: {repo.resolve()}",
            root=str(repo),
            budget=Budget(steps=25),
        )
        loop = WorkLoop(settings, _Box(), brief)

        started = time.monotonic()
        result = await loop.run()
        wall = time.monotonic() - started

        print(f"[live] orchestrator status: {result.status}")
        print(f"[live] commits: {loop._commits or '(none)'}")
        print(f"[live] wall time: {wall:.1f}s")
        print("[live] orchestrator summary:")
        print(result.summary)

        if result.status != "done" or not loop._commits:
            print("[live] no worker commit produced — FAIL")
            return 1

        sha = loop._commits[-1]
        merged = MergeGate(repo, "release", CHECK).attempt(sha)
        print(f"[live] merge gate: {merged.status}")

        ok = result.status == "done" and merged.status == "merged"
        print(f"[live] {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
