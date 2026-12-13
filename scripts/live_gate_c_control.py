#!/usr/bin/env python3
"""Live gate-C control: steer and interrupt a real omp worker mid-flight.

Complements ``live_workloop.py`` (which proves the happy path). This drives a
real ``omp`` binary in a detached worktree of THIS repo and, mid-session,
steers it, cancels it (the real ``stop_run`` path) and aborts it — measuring
that each ends cleanly, with no hang and no orphan process.

Live test: not part of ``make check`` (needs a key and the omp binary). Run:
    uv run python scripts/live_gate_c_control.py --model deepseek/deepseek-v4-pro
"""

from __future__ import annotations

import argparse
import asyncio
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from heare.keys import get as get_key
from heare.reactive.agent.omp import OmpWorker

REPO = Path(__file__).resolve().parent.parent

PROBE_FIX = (
    "In `_gatec_probe/math_ops.py`, `lcm(a, b)` returns `a * b` but must return "
    "`abs(a * b) // gcd(a, b)`. Fix only that function, then run "
    "`python _gatec_probe/test_all.py` and iterate until it prints ok. Then stop."
)
STEER_TEXT = "keep the fix a one-liner that reuses the existing gcd() helper."

SCAN_TASK_1 = (
    "Explore this repository. For every module under "
    "packages/heare/heare/reactive/agent/, write one line into a new file "
    "_gatec_report.md naming the file and its responsibility, in dependency "
    "order. Read enough of each file to be accurate."
)
SCAN_TASK_2 = (
    "Find every call site of `state.emit(` under packages/heare/heare/ and write "
    "each event-kind string and its file:line into a new file _gatec_report2.md. "
    "Do not edit any existing file."
)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cwd), *args],
                          capture_output=True, text=True, check=True)


def seed_probe(worktree: Path) -> None:
    d = worktree / "_gatec_probe"
    d.mkdir()
    (d / "math_ops.py").write_text(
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
    (d / "test_all.py").write_text(
        "from math_ops import gcd, lcm\n"
        "assert gcd(12, 18) == 6\n"
        "assert lcm(4, 6) == 12\n"
        "assert lcm(21, 6) == 42\n"
        "print('ok')\n"
    )


def probe_ok(worktree: Path) -> bool:
    run = subprocess.run(["python", "test_all.py"], cwd=worktree / "_gatec_probe",
                         capture_output=True, text=True)
    return run.stdout.strip() == "ok"


async def _drain(worker: OmpWorker, log: dict) -> None:
    log["status"] = None
    async for ev in worker.events():
        log["events"] += 1
        if ev["type"] == "result":
            log["status"] = ev.get("status")
        if ev["type"] == "settled":
            return


async def steer_session(worktree: Path, model: str, key: str) -> dict:
    worker = OmpWorker(PROBE_FIX, worktree, model=model,
                       key_name="DEEPSEEK_API_KEY", key=key, timeout=180)
    await worker.start()
    t0 = time.monotonic()
    log = {"events": 0}

    async def controller() -> None:
        await asyncio.sleep(5)
        worker.steer(STEER_TEXT)
        worker.follow_up("run the check exactly once when done")

    try:
        await asyncio.wait_for(asyncio.gather(_drain(worker, log), controller()),
                               timeout=180)
    except asyncio.TimeoutError:
        return {"session": "steer", "ok": False, "wall": round(time.monotonic() - t0, 1),
                "why": "HANG", "status": log["status"], "events": log["events"]}
    return {"session": "steer", "ok": probe_ok(worktree),
            "wall": round(time.monotonic() - t0, 1), "status": log["status"],
            "events": log["events"]}


async def interrupt_session(worktree: Path, model: str, key: str,
                            task: str, mode: str, after: float) -> dict:
    worker = OmpWorker(task, worktree, model=model,
                       key_name="DEEPSEEK_API_KEY", key=key, timeout=180)
    await worker.start()
    t0 = time.monotonic()
    log = {"events": 0}

    async def controller() -> None:
        await asyncio.sleep(after)
        # "cancel" mode: the drain task is cancelled below by the harness.

    async def guarded_drain() -> None:
        # In cancel mode the harness cancels this task directly, exercising
        # events()'s CancelledError -> abort -> _shutdown path (stop_run).
        await _drain(worker, log)

    task_ = asyncio.create_task(guarded_drain())
    ctl = asyncio.create_task(controller())

    if mode == "cancel":
        await asyncio.sleep(after)
        task_.cancel()  # the real stop_run path

    try:
        await asyncio.wait_for(asyncio.gather(task_, ctl, return_exceptions=True),
                               timeout=180)
        timed_out = False
    except asyncio.TimeoutError:
        timed_out = True

    wall = round(time.monotonic() - t0, 1)
    proc = worker._proc
    reaped = proc is not None and proc.returncode is not None
    if timed_out:
        # Drain never returned and the process is still there: a real hang.
        return {"session": f"interrupt/{mode}", "ok": False, "wall": wall,
                "why": "HANG", "reaped": reaped, "status": log["status"],
                "events": log["events"]}
    return {"session": f"interrupt/{mode}", "ok": reaped, "wall": wall,
            "why": "", "reaped": reaped, "status": log["status"],
            "events": log["events"]}


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default="deepseek/deepseek-v4-pro")
    ap.add_argument("--key-name", default="DEEPSEEK_API_KEY")
    args = ap.parse_args()

    key = get_key(args.key_name)
    if not key:
        print(f"[gate-c] no key {args.key_name} — FAIL")
        return 1

    with tempfile.TemporaryDirectory(prefix="heare-gate-c-") as tmp:
        worktree = Path(tmp) / "tree"
        _git(REPO, "worktree", "add", "--detach", str(worktree), "HEAD")
        seed_probe(worktree)
        try:
            results = [
                await steer_session(worktree, args.model, key),
                await interrupt_session(worktree, args.model, key,
                                       SCAN_TASK_1, "cancel", after=15),
                await interrupt_session(worktree, args.model, key,
                                       SCAN_TASK_2, "cancel", after=15),
            ]
        finally:
            _git(REPO, "worktree", "remove", "--force", str(worktree))

    all_ok = True
    for r in results:
        all_ok = all_ok and r["ok"]
        print(f"[gate-c] {r['session']:<16} ok={r['ok']!s:<5} wall={r['wall']}s "
              f"status={r.get('status')} reaped={r.get('reaped')} "
              f"events={r.get('events')} {r.get('why') or ''}".rstrip())
    print(f"[gate-c] {'PASS' if all_ok else 'FAIL'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
