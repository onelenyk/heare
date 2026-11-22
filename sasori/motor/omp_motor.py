"""Hardened `omp --mode rpc` transport with proprioception, host-tools, and watchdog."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from sasori.core.bus import Event, EventBus

logger = logging.getLogger("sasori.motor")

VALID_THINKING_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max", "auto")
STDIO_READ_LIMIT = 16 * 1024 * 1024  # 16 MiB avoids LimitOverrunError on large tool output


@dataclass(frozen=True)
class HostToolSpec:
    """Host tool exposed to `omp` inside `set_host_tools`."""

    name: str
    description: str
    parameters: dict[str, object]
    handler: Callable[[dict[str, object]], Awaitable[str]]
    pauses_idle_watchdog: bool = False


@dataclass(frozen=True)
class OmpMotorConfig:
    """Configuration for an isolated `omp --mode rpc` process."""

    cwd: Path
    session_dir: Path
    stderr_log: Path
    model: str = "openrouter/google/gemini-2.5-flash-lite"
    profile: str = "sasori-action"
    max_cost_usd: float = 0.05
    thinking_level: str = "low"
    idle_timeout_s: float = 20.0
    total_timeout_s: float = 120.0
    host_tool_timeout_s: float = 15.0
    system_prompt: str | None = None
    tools: str | None = None
    api_key: str | None = None

    def normalized_thinking(self) -> str:
        return self.thinking_level if self.thinking_level in VALID_THINKING_LEVELS else "low"


@dataclass
class MotorResult:
    text: str
    tool_calls: list[dict[str, object]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    elapsed_ms: float = 0.0
    timed_out: bool = False


class OmpMotor:
    """Asyncio JSONL RPC client for `omp --mode rpc --no-ui`."""

    def __init__(
        self,
        config: OmpMotorConfig,
        *,
        bus: EventBus | None = None,
        host_tools: list[HostToolSpec] | None = None,
    ) -> None:
        self.config = config
        self.bus = bus
        self._host_tools = {t.name: t for t in (host_tools or [])}
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_fh = None
        self._write_queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=256)
        self._writer_task: asyncio.Task[None] | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._host_tasks: set[asyncio.Task[None]] = set()
        self._pending_responses: dict[str, asyncio.Future[dict[str, object]]] = {}
        self._ready_fut: asyncio.Future[dict[str, object]] | None = None
        self._turn_done_fut: asyncio.Future[None] | None = None
        self._last_activity: float = 0.0
        self._waiting_on_human: int = 0
        self._turn_text: list[str] = []
        self._turn_tools: list[dict[str, object]] = []
        self._turn_errors: list[str] = []
        self.ready_info: dict[str, object] = {}
        self.available_thinking_levels: list[str] = []

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(self, handshake_timeout_s: float = 10.0) -> dict[str, object]:
        """Spawn `omp --mode rpc`, await `ready`, negotiate state and host tools."""
        if self.is_running:
            return self.ready_info

        self.config.session_dir.mkdir(parents=True, exist_ok=True)
        self.config.stderr_log.parent.mkdir(parents=True, exist_ok=True)
        self._stderr_fh = self.config.stderr_log.open("w", encoding="utf-8")

        cmd = [
            "omp",
            "--mode",
            "rpc",
            "--no-ui",
            "--profile",
            self.config.profile,
            "--session-dir",
            str(self.config.session_dir),
            "--model",
            self.config.model,
            "--no-context-files",
            "--no-extensions",
            "--max-cost",
            f"{self.config.max_cost_usd:.4f}",
        ]
        if self.config.system_prompt:
            cmd.extend(["--system-prompt", self.config.system_prompt])
        if self.config.tools:
            cmd.extend(["--tools", self.config.tools])
        if self.config.api_key:
            cmd.extend(["--api-key", self.config.api_key])

        loop = asyncio.get_running_loop()
        self._ready_fut = loop.create_future()
        self._last_activity = time.monotonic()

        self._proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(self.config.cwd),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=self._stderr_fh,
            limit=STDIO_READ_LIMIT,
            start_new_session=True,
        )
        self._writer_task = asyncio.create_task(self._writer_loop(), name="omp-stdin-writer")
        self._reader_task = asyncio.create_task(self._reader_loop(), name="omp-stdout-reader")

        self.ready_info = await asyncio.wait_for(self._ready_fut, timeout=handshake_timeout_s)
        state_resp = await self._call({"type": "get_state"}, timeout_s=handshake_timeout_s)
        levels_resp = await self._call(
            {"type": "get_available_thinking_levels"}, timeout_s=handshake_timeout_s
        )
        levels_data = levels_resp.get("data", {})
        if isinstance(levels_data, dict) and isinstance(levels_data.get("levels"), list):
            self.available_thinking_levels = [str(x) for x in levels_data["levels"]]

        desired = self.config.normalized_thinking()
        if desired in self.available_thinking_levels:
            await self._call(
                {"type": "set_thinking_level", "level": desired}, timeout_s=handshake_timeout_s
            )

        if self._host_tools:
            tools_payload = [
                {
                    "name": spec.name,
                    "description": spec.description,
                    "loadMode": "essential",
                    "parameters": spec.parameters,
                }
                for spec in self._host_tools.values()
            ]
            await self._call(
                {"type": "set_host_tools", "tools": tools_payload}, timeout_s=handshake_timeout_s
            )

        return dict(state_resp.get("data", {})) if isinstance(state_resp.get("data"), dict) else {}

    async def _send_raw(self, payload: dict[str, object]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False) + "\n"
        await self._write_queue.put(encoded)

    async def _call(self, payload: dict[str, object], timeout_s: float = 10.0) -> dict[str, object]:
        req_id = str(payload.get("id") or f"req-{uuid.uuid4().hex[:8]}")
        body = {**payload, "id": req_id}
        fut: asyncio.Future[dict[str, object]] = asyncio.get_running_loop().create_future()
        self._pending_responses[req_id] = fut
        try:
            await self._send_raw(body)
            return await asyncio.wait_for(fut, timeout=timeout_s)
        finally:
            self._pending_responses.pop(req_id, None)

    async def _writer_loop(self) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        while True:
            line = await self._write_queue.get()
            if line is None:
                break
            self._proc.stdin.write(line.encode("utf-8"))
            await self._proc.stdin.drain()

    async def _reader_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        while True:
            raw = await self._proc.stdout.readline()
            if not raw:
                if self._ready_fut and not self._ready_fut.done():
                    self._ready_fut.set_exception(RuntimeError("omp exited before ready frame"))
                if self._turn_done_fut and not self._turn_done_fut.done():
                    self._turn_done_fut.set_exception(RuntimeError("omp stdout closed mid-turn"))
                break

            self._last_activity = time.monotonic()
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                frame = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(frame, dict):
                continue

            ftype = str(frame.get("type", ""))
            self._emit_telemetry(ftype, frame)

            if ftype == "ready" and self._ready_fut and not self._ready_fut.done():
                self._ready_fut.set_result(frame)
            elif ftype == "response":
                req_id = str(frame.get("id", ""))
                fut = self._pending_responses.get(req_id)
                if fut and not fut.done():
                    fut.set_result(frame)
            elif ftype == "host_tool_call":
                task = asyncio.create_task(self._execute_host_tool(frame))
                self._host_tasks.add(task)
                task.add_done_callback(self._host_tasks.discard)
            elif ftype == "message_update":
                ev = frame.get("assistantMessageEvent")
                if isinstance(ev, dict) and ev.get("type") == "text_delta":
                    self._turn_text.append(str(ev.get("delta", "")))
            elif ftype == "tool_execution_start":
                self._turn_tools.append(frame)
            elif ftype == "message_end":
                msg = frame.get("message")
                if isinstance(msg, dict) and msg.get("errorMessage"):
                    self._turn_errors.append(str(msg["errorMessage"]))
            elif ftype == "error":
                self._turn_errors.append(str(frame.get("message") or frame))
            elif ftype in ("agent_end", "turn_end_error") and (
                self._turn_done_fut and not self._turn_done_fut.done()
            ):
                self._turn_done_fut.set_result(None)

    def _emit_telemetry(self, ftype: str, frame: dict[str, object]) -> None:
        if self.bus is None:
            return
        if ftype in (
            "message_update",
            "tool_execution_start",
            "tool_execution_end",
            "host_tool_call",
            "error",
            "advisor_cost_changed",
        ):
            self.bus.publish_telemetry(
                Event(kind=f"omp.{ftype}", payload={"profile": self.config.profile, "frame": frame})
            )

    async def _execute_host_tool(self, req: dict[str, object]) -> None:
        """Execute a host tool call asynchronously so stdout reader never deadlocks."""
        req_id = str(req.get("id", ""))
        tool_name = str(req.get("toolName", ""))
        args = req.get("arguments")
        arg_dict = args if isinstance(args, dict) else {}

        spec = self._host_tools.get(tool_name)
        if spec is None:
            await self._send_raw(
                {
                    "type": "host_tool_result",
                    "id": req_id,
                    "isError": True,
                    "result": {"content": [{"type": "text", "text": f"Unknown tool: {tool_name}"}], "isError": True},
                }
            )
            return

        if spec.pauses_idle_watchdog:
            self._waiting_on_human += 1
        try:
            text_out = await asyncio.wait_for(
                spec.handler(arg_dict), timeout=self.config.host_tool_timeout_s
            )
            await self._send_raw(
                {
                    "type": "host_tool_result",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": text_out}]},
                }
            )
        except (TimeoutError, OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
            await self._send_raw(
                {
                    "type": "host_tool_result",
                    "id": req_id,
                    "isError": True,
                    "result": {"content": [{"type": "text", "text": f"Host tool error: {exc}"}], "isError": True},
                }
            )
        finally:
            self._last_activity = time.monotonic()
            if spec.pauses_idle_watchdog:
                self._waiting_on_human = max(0, self._waiting_on_human - 1)

    async def prompt(self, message: str) -> MotorResult:
        """Send a prompt and await completion with idle+total watchdog enforcement."""
        if not self.is_running:
            raise RuntimeError("OmpMotor is not running; call start() first")

        self._turn_text.clear()
        self._turn_tools.clear()
        self._turn_errors.clear()
        self._turn_done_fut = asyncio.get_running_loop().create_future()
        self._last_activity = time.monotonic()
        t0 = time.monotonic()

        await self._send_raw({"id": f"p-{uuid.uuid4().hex[:8]}", "type": "prompt", "message": message})

        timed_out = False
        while not self._turn_done_fut.done():
            await asyncio.sleep(0.05)
            now = time.monotonic()
            if now - t0 > self.config.total_timeout_s:
                timed_out = True
                break
            if self._waiting_on_human == 0 and (now - self._last_activity > self.config.idle_timeout_s):
                timed_out = True
                break

        if timed_out:
            await self.abort()
            self._turn_errors.append("Motor watchdog timeout")

        return MotorResult(
            text="".join(self._turn_text).strip(),
            tool_calls=list(self._turn_tools),
            errors=list(self._turn_errors),
            elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
            timed_out=timed_out,
        )

    async def abort(self) -> None:
        if self.is_running:
            try:
                await self._send_raw({"id": f"ab-{uuid.uuid4().hex[:8]}", "type": "abort"})
            except (OSError, RuntimeError) as exc:
                logger.debug("abort send ignored: %s", exc)
        if self._turn_done_fut and not self._turn_done_fut.done():
            self._turn_done_fut.set_result(None)

    async def stop(self) -> int | None:
        """Tear down process group cleanly without orphan survivors."""
        for t in list(self._host_tasks):
            t.cancel()
        if self._writer_task:
            await self._write_queue.put(None)
            try:
                await asyncio.wait_for(self._writer_task, timeout=1.0)
            except (TimeoutError, asyncio.CancelledError):
                self._writer_task.cancel()

        rc: int | None = None
        if self._proc is not None:
            if self._proc.returncode is None:
                try:
                    pgid = os.getpgid(self._proc.pid)
                    os.killpg(pgid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(self._proc.wait(), timeout=3.0)
                except TimeoutError:
                    if self._proc.returncode is None:
                        try:
                            pgid = os.getpgid(self._proc.pid)
                            os.killpg(pgid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        await self._proc.wait()
            rc = self._proc.returncode

        if self._reader_task and not self._reader_task.done():
            self._reader_task.cancel()
            try:
                await self._reader_task
            except (asyncio.CancelledError, OSError, RuntimeError) as exc:
                logger.debug("reader teardown: %s", exc)

        if self._stderr_fh is not None:
            self._stderr_fh.close()
            self._stderr_fh = None
        return rc


class ActionMotor(OmpMotor):
    """Dedicated OmpMotor for general tasks in the working directory."""


class BuilderMotor:
    """Ephemeral OmpMotor scoped strictly to an isolated git worktree."""

    @staticmethod
    async def run_in_worktree(
        worktree_dir: Path,
        *,
        task_prompt: str,
        session_dir: Path,
        stderr_log: Path,
        model: str = "openrouter/google/gemini-2.5-flash-lite",
        max_cost_usd: float = 0.05,
        bus: EventBus | None = None,
    ) -> MotorResult:
        motor = OmpMotor(
            OmpMotorConfig(
                cwd=worktree_dir,
                session_dir=session_dir,
                stderr_log=stderr_log,
                model=model,
                profile="sasori-builder",
                max_cost_usd=max_cost_usd,
                thinking_level="medium",
            ),
            bus=bus,
        )
        try:
            await motor.start()
            return await motor.prompt(task_prompt)
        finally:
            await motor.stop()
