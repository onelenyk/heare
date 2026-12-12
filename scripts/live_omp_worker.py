#!/usr/bin/env python3
"""Live end-to-end: run_worker(executor="omp") → real omp → merge gate.

Це справжній прогін адаптера (не спайк-скрипт, не monkeypatch): `run_worker`
із `worker_executor="omp"` жене реальний бінарник omp на реальному ключі
deepseek у worktree, потім збирає диф і мержить через MergeGate.

Live-тест: не входить у `make check` (потребує ключа й omp). Запуск:
    uv run python scripts/live_omp_worker.py --model deepseek/deepseek-v4-pro
"""

from __future__ import annotations

import argparse
import asyncio
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from heare.keys import get as get_key
from heare.reactive.agent.contracts import TaskBrief
from heare.reactive.agent.merge_queue import MergeGate
from heare.reactive.agent.subagent import run_worker

# Сценарій «stats»: два реальні баги (median для парної довжини, variance n vs n-1).
TASK = (
    "The asserts in test_stats.py fail. Find and fix the bugs in stats.py so all "
    "of them pass — run `python test_stats.py` to confirm and iterate until it "
    "prints ok. Then stop."
)
CHECK = "python test_stats.py"


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cwd), *args],
                          capture_output=True, text=True, check=True)


def seed(repo: Path) -> None:
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "trunk")
    (repo / "stats.py").write_text(
        "def mean(xs):\n"
        "    return sum(xs) / len(xs)\n\n\n"
        "def median(xs):\n"
        "    s = sorted(xs)\n"
        "    n = len(s)\n"
        "    if n % 2:\n"
        "        return s[n // 2]\n"
        "    return s[n // 2]\n\n\n"
        "def variance(xs):\n"
        "    \"\"\"Sample variance (divide by n-1).\"\"\"\n"
        "    m = mean(xs)\n"
        "    return sum((x - m) ** 2 for x in xs) / len(xs)\n\n\n"
        "def stddev(xs):\n"
        "    return variance(xs) ** 0.5\n")
    (repo / "test_stats.py").write_text(
        "from stats import mean, median, variance, stddev\n\n"
        "assert mean([1, 2, 3, 4]) == 2.5\n"
        "assert median([1, 2, 3, 4]) == 2.5\n"
        "assert median([3, 1, 2]) == 2\n"
        "assert median([7]) == 7\n"
        "assert abs(variance([1, 2, 3, 4]) - 5 / 3) < 1e-9\n"
        "assert abs(stddev([1, 2, 3, 4]) - (5 / 3) ** 0.5) < 1e-9\n"
        "print('ok')\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=Live", "-c", "user.email=live@heare.invalid",
         "commit", "-q", "-m", "seed")
    _git(repo, "branch", "release")


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", required=True, help="напр. deepseek/deepseek-v4-pro")
    ap.add_argument("--key-name", default="DEEPSEEK_API_KEY")
    args = ap.parse_args()

    key = get_key(args.key_name)
    if not key:
        print(f"[live] нема ключа {args.key_name} — FAIL")
        return 1

    settings = SimpleNamespace(worker_executor="omp",
                               deepseek_api_key=key,
                               deepseek_model=args.model.split("/", 1)[-1])

    with tempfile.TemporaryDirectory(prefix="heare-live-") as tmp:
        repo = Path(tmp) / "repo"
        seed(repo)

        result = await run_worker(
            settings, None, TaskBrief(role="worker", goal=TASK), str(repo))

        print(f"[live] worker status: {result.status}")
        print(f"[live] commit: {result.commit or '(нема)'}")
        if result.status != "done" or not result.commit:
            print(f"[live] summary: {result.summary}")
            return 1

        merged = MergeGate(repo, "release", CHECK).attempt(result.commit)
        print(f"[live] merge gate: {merged.status}")

    return 0 if merged.status == "merged" else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
