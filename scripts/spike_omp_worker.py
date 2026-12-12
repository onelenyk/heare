#!/usr/bin/env python3
"""Spike: чи omp headless у worktree віддає диф, який наш merge gate змержить.

Відповідає на гейт A з docs/product/omp-adapter.md §10. Правило coworker.md
§11.2: спайк живе в scripts/, видаляється після рішення, не є продуктовим кодом.

Запуск (ключ береться зі сховища heare — env/keyring/keys.json):
    uv run python scripts/spike_omp_worker.py --model deepseek/deepseek-v4-pro
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from heare.keys import get as get_key
from heare.reactive.agent.merge_queue import MergeGate

TASK = (
    "Fix calc.py so that add(a, b) returns their sum (it currently subtracts). "
    "Run `python test_calc.py` to confirm it passes, then stop."
)

# Сценарії: задача + команда перевірки (stdlib-only, щоб merge gate ганяв без
# залежностей). «hard» — два файли, дві тонкі баги, omp сам має їх знайти.
SCENARIOS = {
    "easy": {
        "task": TASK,
        "check": "python test_calc.py",
    },
    "hard": {
        "task": (
            "The asserts in test_textutil.py fail. Find and fix the bugs so all "
            "of them pass — you must run `python test_textutil.py` to confirm "
            "and iterate until it prints ok. app.py is correct; only textutil.py "
            "needs fixing. Then stop."
        ),
        "check": "python test_textutil.py",
    },
    "harder": {
        "task": (
            "The asserts in test_stats.py fail. Find and fix the bugs in "
            "stats.py so all of them pass — run `python test_stats.py` to "
            "confirm and iterate until it prints ok. Then stop."
        ),
        "check": "python test_stats.py",
    },
}


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)


def seed_repo(root: Path, scenario: str = "easy") -> Path:
    """Засіяти репо з багом: гілка release + окремий worktree для omp."""
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "trunk")
    if scenario == "harder":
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
            "    \"\"\"Sample variance (divide by n-1).\"\"\"\n"
            "    m = mean(xs)\n"
            "    return sum((x - m) ** 2 for x in xs) / len(xs)\n"
            "\n"
            "\n"
            "def stddev(xs):\n"
            "    return variance(xs) ** 0.5\n")
        (repo / "test_stats.py").write_text(
            "from stats import mean, median, variance, stddev\n"
            "\n"
            "assert mean([1, 2, 3, 4]) == 2.5\n"
            "assert median([1, 2, 3, 4]) == 2.5\n"
            "assert median([3, 1, 2]) == 2\n"
            "assert median([7]) == 7\n"
            "assert abs(variance([1, 2, 3, 4]) - 5 / 3) < 1e-9\n"
            "assert abs(stddev([1, 2, 3, 4]) - (5 / 3) ** 0.5) < 1e-9\n"
            "print('ok')\n")
    elif scenario == "hard":
        (repo / "textutil.py").write_text(
            "def title_case(s):\n"
            "    \"\"\"Title-case, keeping all-caps words like API/URL intact.\"\"\"\n"
            "    out = []\n"
            "    for w in s.split():\n"
            "        out.append(w if w.isupper() else w.capitalize())\n"
            "    return ' '.join(out)\n"
            "\n"
            "\n"
            "def slugify(s):\n"
            "    \"\"\"Lowercase, collapse non-alnum runs to one '-', no edge hyphens.\"\"\"\n"
            "    import re\n"
            "    return re.sub(r'[^a-z0-9]+', '-', s.lower())\n")
        (repo / "app.py").write_text(
            "from textutil import title_case, slugify\n"
            "\n"
            "\n"
            "def heading(s):\n"
            "    return title_case(s)\n"
            "\n"
            "\n"
            "def permalink(s):\n"
            "    return slugify(s)\n")
        (repo / "test_textutil.py").write_text(
            "from textutil import title_case, slugify\n"
            "from app import heading, permalink\n"
            "\n"
            "assert title_case('hello world') == 'Hello World'\n"
            "assert title_case('API reference') == 'API Reference'\n"
            "assert title_case(\"don't stop\") == \"Don't Stop\"\n"
            "assert slugify('Hello, World!') == 'hello-world'\n"
            "assert slugify('  a  b  c  ') == 'a-b-c'\n"
            "assert slugify('Foo & Bar') == 'foo-bar'\n"
            "assert heading('my api') == 'My Api'\n"
            "assert permalink('My Post!') == 'my-post'\n"
            "print('ok')\n")
    else:
        (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
        (repo / "test_calc.py").write_text(
            "from calc import add\n"
            "assert add(2, 3) == 5, f'got {add(2, 3)}'\n"
            "print('ok')\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=Spike", "-c", "user.email=spike@heare.invalid",
         "commit", "-q", "-m", "seed")
    _git(repo, "branch", "release")
    return repo


async def drive_omp(omp: str, cwd: Path, model: str, key_name: str,
                    key: str, task: str, timeout: float) -> dict:
    """Запустити omp headless, скормити задачу, дочекатись session_settled.

    Ключ heare віддається omp через його env, тому окремий ключ omp не
    потрібен — лише збіг `key_name` із провайдером `--model`.
    """
    proc = await asyncio.create_subprocess_exec(
        omp, "--mode", "rpc", "--no-session", "--cwd", str(cwd),
        "--model", model,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env={**os.environ, key_name: key},
    )

    status: str | None = None
    settled = asyncio.Event()

    def send(obj: dict) -> None:
        proc.stdin.write((json.dumps(obj) + "\n").encode())

    async def read_loop() -> None:
        nonlocal status
        assert proc.stdout is not None
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            try:
                frame = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = frame.get("type")
            if kind == "ready":
                print(f"[omp] ready v{frame.get('protocolVersion')}")
            elif kind == "prompt_result":
                status = frame.get("status")
                print(f"[omp] prompt_result: status={status} "
                      f"settled={frame.get('sessionSettled')}")
            elif kind == "session_settled":
                settled.set()
                print("[omp] session_settled")
            elif kind == "response" and not frame.get("success"):
                print(f"[omp] command failed: {frame.get('error')}")

    reader = asyncio.create_task(read_loop())
    # дочекатись ready, перш ніж слати prompt
    send({"id": "p1", "type": "prompt", "message": task})
    await proc.stdin.drain()

    err = ""
    try:
        await asyncio.wait_for(settled.wait(), timeout)
    except asyncio.TimeoutError:
        err = f"timeout after {timeout}s"
    finally:
        proc.stdin.close()
        await proc.wait()
        await reader
        assert proc.stderr is not None
        err = err or (await proc.stderr.read()).decode()

    return {"status": status, "stderr": err}


def collect_commit(repo: Path, worktree: Path) -> str:
    """Зафіксувати зміни omp у worktree й повернути SHA — як run_worker."""
    status = _git(worktree, "status", "--porcelain")
    if not status.stdout.strip():
        print("[spike] omp нічого не змінив — FAIL")
        sys.exit(1)
    print("[spike] що змінив omp:")
    print(_git(worktree, "diff", "--stat").stdout.strip() or "(лише нові файли)")
    print(status.stdout.strip())
    _git(worktree, "add", "-A")
    _git(worktree, "-c", "user.name=omp-worker",
         "-c", "user.email=worker@heare.invalid", "commit", "-q",
         "-m", "omp worker: fix add")
    sha = _git(worktree, "rev-parse", "HEAD").stdout.strip()
    # тримати SHA досяжним для merge gate (як run_worker: update-ref)
    _git(repo, "update-ref", f"refs/heare/spike/{sha[:12]}", sha)
    return sha


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--omp", default="omp", help="шлях до бінарника omp")
    ap.add_argument("--model", required=True, help="модель, напр. deepseek/deepseek-v4-pro")
    ap.add_argument("--key-name", default="DEEPSEEK_API_KEY",
                    help="імʼя ключа heare; має збігатись із провайдером --model")
    ap.add_argument("--scenario", choices=sorted(SCENARIOS), default="hard",
                    help="який сценарій гнати (за замовчуванням hard)")
    ap.add_argument("--timeout", type=float, default=300.0)
    args = ap.parse_args()
    scenario = SCENARIOS[args.scenario]

    with tempfile.TemporaryDirectory(prefix="heare-spike-") as tmp:
        repo = seed_repo(Path(tmp), args.scenario)
        worktree = repo.parent / "wt"
        _git(repo, "worktree", "add", "-q", "--detach", str(worktree), "trunk")

        key = get_key(args.key_name)
        if not key:
            print(f"[spike] нема ключа {args.key_name} ні в env, ні в keyring, "
                  f"ні в keys.json — FAIL")
            return 1

        outcome = await drive_omp(args.omp, worktree, args.model,
                                  args.key_name, key, scenario["task"],
                                  args.timeout)
        if outcome["status"] != "completed":
            print(f"[spike] omp не завершив задачу: {outcome['status']} — FAIL")
            if outcome["stderr"]:
                print(f"[spike] stderr:\n{outcome['stderr']}")
            return 1

        sha = collect_commit(repo, worktree)
        print(f"[spike] worker SHA: {sha}")

        # тут і є питання гейту A: чи приймає наш merge gate диф omp
        result = MergeGate(repo, "release", scenario["check"]).attempt(sha)
        print(f"[spike] merge gate: {result.status}")

    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
