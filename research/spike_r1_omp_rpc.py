"""Spike R1: Verify `omp --mode rpc` wire protocol, isolation, and process teardown."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

STDERR_LOG = Path("/tmp/omp_spike_r1.stderr.log")
SESSION_DIR = Path("/tmp/omp-sess-r1")
PROFILE = "sasori-test"


def snapshot_tree(root: Path) -> dict[str, tuple[int, float]]:
    """Return relative file paths -> (size, mtime) under root."""
    if not root.exists():
        return {}
    out: dict[str, tuple[int, float]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[str(p.relative_to(root))] = (st.st_size, round(st.st_mtime, 3))
    return out


async def read_frames_until(
    reader: asyncio.StreamReader,
    timeout_s: float,
    stop_on: callable | None = None,
) -> list[dict]:
    """Read JSONL frames until timeout or stop_on(frame) is True."""
    frames: list[dict] = []
    deadline = time.monotonic() + timeout_s
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            break
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=rem)
        except asyncio.TimeoutError:
            break
        if not raw:
            frames.append({"_eof": True})
            break
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            frame = json.loads(line)
        except json.JSONDecodeError:
            frame = {"_raw": line}
        frames.append(frame)
        if stop_on and stop_on(frame):
            break
    return frames


async def main() -> int:
    if SESSION_DIR.exists():
        shutil.rmtree(SESSION_DIR)
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    if STDERR_LOG.exists():
        STDERR_LOG.unlink()

    omp_home = Path.home() / ".omp"
    before_omp_home = snapshot_tree(omp_home)

    cmd = [
        "omp",
        "--mode",
        "rpc",
        "--no-ui",
        "--profile",
        PROFILE,
        "--session-dir",
        str(SESSION_DIR),
        "--model",
        "openai/gpt-4o-mini",
        "--api-key",
        "dummy-spike-key",
        "--no-context-files",
        "--no-extensions",
        "--max-cost",
        "0.05",
    ]
    print(f"SPAWN: {' '.join(cmd)}")
    t0 = time.monotonic()
    stderr_fh = STDERR_LOG.open("w", encoding="utf-8")
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=stderr_fh,
        limit=16 * 1024 * 1024,
        start_new_session=True,
    )
    assert proc.stdin is not None and proc.stdout is not None

    # 1. Wait briefly to see if `ready` arrives unsolicited on startup.
    startup_frames = await read_frames_until(
        proc.stdout,
        timeout_s=3.0,
        stop_on=lambda f: f.get("type") == "ready" or "_eof" in f,
    )
    first_frame_ms = (time.monotonic() - t0) * 1000.0
    print(f"STARTUP_WAIT_MS: {first_frame_ms:.1f}")
    print(f"STARTUP_FRAMES: {json.dumps(startup_frames, ensure_ascii=False)}")

    # 2. Probe RPC commands sequentially with 10s timeout each.
    probes = [
        {"id": "req-1", "type": "get_state"},
        {"id": "req-2", "type": "get_available_thinking_levels"},
        {"id": "req-3", "type": "set_thinking_level", "level": "low"},
        {
            "id": "req-4",
            "type": "set_host_tools",
            "tools": [
                {
                    "name": "core_memory_search",
                    "description": "Search Sasori core memory",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": ["query"],
                    },
                }
            ],
        },
    ]

    for payload in probes:
        if proc.returncode is not None:
            print(f"PROCESS_EXITED_EARLY: rc={proc.returncode}")
            break
        t_cmd = time.monotonic()
        line = json.dumps(payload) + "\n"
        proc.stdin.write(line.encode("utf-8"))
        await proc.stdin.drain()

        resp = await read_frames_until(
            proc.stdout,
            timeout_s=10.0,
            stop_on=lambda f, pid=payload["id"]: (
                f.get("type") == "response" and f.get("id") == pid
            )
            or f.get("type") == "error"
            or "_eof" in f,
        )
        dt_ms = (time.monotonic() - t_cmd) * 1000.0
        print(f"PROBE {payload['type']} ({dt_ms:.1f} ms): {json.dumps(resp, ensure_ascii=False)}")

    # 3. Clean process-group teardown & orphan check.
    teardown_method = "already_exited"
    if proc.returncode is None:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
            teardown_method = "SIGTERM"
        except asyncio.TimeoutError:
            os.killpg(pgid, signal.SIGKILL)
            await proc.wait()
            teardown_method = "SIGKILL"
    stderr_fh.close()

    ps_out = subprocess.check_output(
        ["ps", "-eo", "pid,ppid,pgid,comm,args"], text=True
    )
    orphans = [
        row for row in ps_out.splitlines()[1:]
        if ("omp" in row and "spike_r1_omp_rpc.py" not in row)
    ]

    after_omp_home = snapshot_tree(omp_home)
    new_or_changed = {
        k: v for k, v in after_omp_home.items()
        if before_omp_home.get(k) != v
    }

    print(f"TEARDOWN: method={teardown_method} rc={proc.returncode}")
    print(f"ORPHAN_PROCESSES: {len(orphans)} -> {orphans}")
    print(f"SESSION_DIR_FILES: {list(snapshot_tree(SESSION_DIR).keys())}")
    print(f"HOME_OMP_DELTA: {json.dumps(new_or_changed, ensure_ascii=False)}")
    stderr_text = STDERR_LOG.read_text(encoding="utf-8", errors="replace").strip()
    print(f"STDERR_BYTES: {len(stderr_text)}")
    if stderr_text:
        print(f"STDERR_TAIL:\n{stderr_text[-1500:]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
