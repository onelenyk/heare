"""Live OpenRouter probe for `omp --mode rpc` with real `host_tool_call` roundtrip."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

STDERR_LOG = Path("/tmp/omp_live_probe.stderr.log")
SESSION_DIR = Path("/tmp/omp-live-probe")
MODELS = (
    "openrouter/google/gemini-2.5-flash-lite",
    "openrouter/openai/gpt-4o-mini",
)


async def run_probe(model: str) -> tuple[bool, dict]:
    if SESSION_DIR.exists():
        shutil.rmtree(SESSION_DIR)
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    if STDERR_LOG.exists():
        STDERR_LOG.unlink()

    cmd = [
        "omp",
        "--mode",
        "rpc",
        "--no-ui",
        "--profile",
        "sasori-live-probe",
        "--session-dir",
        str(SESSION_DIR),
        "--model",
        model,
        "--system-prompt",
        "You are a concise assistant. Always use core_memory_search when asked to search memory.",
        "--tools",
        "read",
        "--no-context-files",
        "--no-extensions",
        "--max-cost",
        "0.05",
    ]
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

    frame_types: list[str] = []
    host_calls: list[dict] = []
    assistant_text: list[str] = []
    cost_info: dict = {}
    error_frames: list[dict] = []
    ready_ms = 0.0
    prompt_ms = 0.0

    async def send(obj: dict) -> None:
        proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))  # type: ignore[union-attr]
        await proc.stdin.drain()  # type: ignore[union-attr]

    async def handle_host_tool(req: dict) -> None:
        host_calls.append(req)
        await send(
            {
                "type": "host_tool_result",
                "id": req["id"],
                "result": {
                    "content": [{"type": "text", "text": "Coolify"}],
                },
            }
        )

    async def read_until(stop_fn, timeout_s: float) -> list[dict]:
        collected: list[dict] = []
        deadline = time.monotonic() + timeout_s
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            try:
                raw = await asyncio.wait_for(proc.stdout.readline(), timeout=rem)  # type: ignore[union-attr]
            except asyncio.TimeoutError:
                break
            if not raw:
                collected.append({"_eof": True})
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            frame = json.loads(line)
            ftype = str(frame.get("type", "unknown"))
            frame_types.append(ftype)
            collected.append(frame)

            if ftype == "host_tool_call":
                asyncio.create_task(handle_host_tool(frame))
            elif ftype == "message_update":
                ev = frame.get("assistantMessageEvent", {})
                if isinstance(ev, dict) and ev.get("type") == "text_delta":
                    assistant_text.append(str(ev.get("delta", "")))
            elif ftype == "message_end":
                msg = frame.get("message", {})
                if isinstance(msg, dict) and msg.get("role") == "assistant":
                    usage = msg.get("usage")
                    if isinstance(usage, dict):
                        cost_info = usage
                    err = msg.get("errorMessage")
                    if err:
                        error_frames.append({"errorMessage": err})
            elif ftype == "error":
                error_frames.append(frame)

            if stop_fn(frame):
                break
        return collected

    try:
        ready_frames = await read_until(
            lambda f: f.get("type") == "ready" or "_eof" in f, timeout_s=5.0
        )
        ready_ms = (time.monotonic() - t0) * 1000.0
        if not any(f.get("type") == "ready" for f in ready_frames):
            return False, {
                "model": model,
                "stage": "ready",
                "stderr": STDERR_LOG.read_text(encoding="utf-8", errors="replace")[-1000:],
            }

        await send({"id": "st1", "type": "get_state"})
        await read_until(
            lambda f: f.get("type") == "response" and f.get("id") == "st1", timeout_s=5.0
        )

        await send(
            {
                "id": "ht1",
                "type": "set_host_tools",
                "tools": [
                    {
                        "name": "core_memory_search",
                        "description": "Search Sasori core memory for facts.",
                        "loadMode": "essential",
                        "parameters": {
                            "type": "object",
                            "properties": {"query": {"type": "string"}},
                            "required": ["query"],
                        },
                    }
                ],
            }
        )
        await read_until(
            lambda f: f.get("type") == "response" and f.get("id") == "ht1", timeout_s=5.0
        )

        t_prompt = time.monotonic()
        await send(
            {
                "id": "p1",
                "type": "prompt",
                "message": (
                    "Call the tool core_memory_search with query='hosting' "
                    "and reply with only the returned hosting name in one word."
                ),
            }
        )
        await read_until(
            lambda f: f.get("type") in ("agent_end", "turn_end_error")
            or (f.get("type") == "response" and f.get("id") == "p1" and not f.get("success"))
            or "_eof" in f,
            timeout_s=30.0,
        )
        prompt_ms = (time.monotonic() - t_prompt) * 1000.0
    finally:
        if proc.returncode is None:
            pgid = os.getpgid(proc.pid)
            os.killpg(pgid, signal.SIGTERM)
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                os.killpg(pgid, signal.SIGKILL)
                await proc.wait()
        stderr_fh.close()

    ps_out = subprocess.check_output(["ps", "-eo", "pid,ppid,comm,args"], text=True)
    orphans = [
        row for row in ps_out.splitlines()[1:]
        if ("omp" in row and "spike_r1_live_openrouter.py" not in row)
    ]

    reply_str = "".join(assistant_text).strip()
    ok = bool(host_calls) and ("coolify" in reply_str.lower()) and not error_frames
    summary = {
        "ok": ok,
        "model": model,
        "ready_ms": round(ready_ms, 1),
        "prompt_ms": round(prompt_ms, 1),
        "observed_frame_types": sorted(set(frame_types)),
        "host_tool_calls": host_calls,
        "assistant_reply": reply_str,
        "usage": cost_info,
        "errors": error_frames,
        "orphan_processes": len(orphans),
        "stderr_tail": STDERR_LOG.read_text(encoding="utf-8", errors="replace")[-600:],
    }
    return ok, summary


async def main() -> int:
    if not os.environ.get("OPENROUTER_API_KEY"):
        print("ERROR: OPENROUTER_API_KEY missing from container environment")
        return 2

    for model in MODELS:
        ok, summary = await run_probe(model)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        if ok:
            return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
