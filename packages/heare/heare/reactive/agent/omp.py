"""Drive one omp coding session in a worktree over omp's newline-delimited RPC.

v1 (docs/product/omp-adapter.md §7): omp edits in the worktree, the person
approves only at the merge gate — ``run()`` (start + drain) is the fire-and-
forget entry point.

v2 (gate B): the live, steerable loop. ``start()`` spawns the process and sends
the prompt; ``events()`` is an async generator that yields ``delta``, ``form``,
``result`` and ``settled`` events until the session settles; the caller steers
mid-flight with ``steer``/``follow_up``/``interrupt`` and answers the ``ask``
tool's forms with ``answer_form``/``cancel_form``.
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import aclosing
from pathlib import Path
from typing import AsyncIterator

_DEFAULT_TIMEOUT = 300.0


class OmpWorker:
    """One omp RPC process doing one task in one worktree."""

    def __init__(self, task: str, worktree: Path, *, model: str,
                 key_name: str, key: str, omp: str = "omp",
                 timeout: float = _DEFAULT_TIMEOUT, ui: bool = True) -> None:
        self._task = task
        self._worktree = worktree
        self._model = model
        self._key_name = key_name
        self._key = key
        self._omp = omp
        self._timeout = timeout
        self._ui = ui
        self._stderr = ""
        self._proc: asyncio.subprocess.Process | None = None
        self._spawn_error: str | None = None

    @property
    def stderr(self) -> str:
        return self._stderr

    async def start(self) -> None:
        """Spawn omp and send the prompt. Raises OSError if spawn fails."""
        mode = "rpc-ui" if self._ui else "rpc"
        try:
            self._proc = await asyncio.create_subprocess_exec(
                self._omp, "--mode", mode, "--no-session",
                "--cwd", str(self._worktree), "--model", self._model,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={**os.environ, self._key_name: self._key},
            )
        except OSError as exc:
            self._spawn_error = str(exc)
            raise
        self._send({"id": "p1", "type": "prompt", "message": self._task})
        assert self._proc.stdin is not None
        await self._proc.stdin.drain()

    async def events(self) -> AsyncIterator[dict]:
        """Yield Event dicts until the session settles (or the process exits).

        Events: ``delta``, ``form``, ``result``, ``settled``.
        """
        proc = self._proc
        if proc is None:
            if self._spawn_error is not None:
                yield {"type": "result", "status": f"spawn-failed: {self._spawn_error}"}
            else:
                yield {"type": "result", "status": "error"}
            yield {"type": "settled"}
            return

        stdout = proc.stdout
        assert stdout is not None
        delta: list[str] = []
        try:
            while True:
                line = await stdout.readline()
                if not line:
                    break
                try:
                    frame = json.loads(line)
                except json.JSONDecodeError:
                    continue
                kind = frame.get("type")
                if kind == "ready":
                    continue
                if kind in ("text_delta", "message_update"):
                    text = frame.get("text") or frame.get("delta") or ""
                    if isinstance(text, str) and text:
                        delta.append(text)
                    continue
                if delta:
                    yield {"type": "delta", "text": "".join(delta)}
                    delta = []
                if kind == "extension_ui_request":
                    if frame.get("method") == "form":
                        yield {
                            "type": "form",
                            "id": frame.get("id"),
                            "html": frame.get("html", ""),
                            "timeout": frame.get("timeout"),
                        }
                    continue
                if kind == "prompt_result":
                    yield {"type": "result", "status": str(frame.get("status") or "error")}
                    continue
                if kind == "session_settled":
                    yield {"type": "settled"}
                    return
            if delta:
                yield {"type": "delta", "text": "".join(delta)}
        except asyncio.CancelledError:
            proc = self._proc
            if proc is not None and proc.stdin is not None and not proc.stdin.is_closing():
                try:
                    self._send({"type": "abort"})
                except RuntimeError:
                    pass
            raise
        finally:
            await self._shutdown()

    def steer(self, text: str) -> None:
        self._send({"type": "steer", "message": text})

    def follow_up(self, text: str) -> None:
        self._send({"type": "follow_up", "message": text})

    def interrupt(self) -> None:
        self._send({"type": "abort"})

    def answer_form(self, form_id: str, data: dict) -> None:
        self._send({"type": "extension_ui_response", "id": form_id, "data": data})

    def cancel_form(self, form_id: str) -> None:
        self._send({"type": "extension_ui_response", "id": form_id, "cancelled": True})

    async def run(self) -> str:
        """v1 convenience: start + drain events, returning the result status."""
        try:
            await self.start()
        except OSError as exc:
            return f"spawn-failed: {exc}"
        status: str | None = None
        try:
            async with asyncio.timeout(self._timeout):
                async with aclosing(self.events()) as events:
                    async for event in events:
                        if event["type"] == "result":
                            status = event["status"]
        except TimeoutError:
            status = "timeout"
        return status or "error"

    def _send(self, obj: dict) -> None:
        if self._proc is None:
            raise RuntimeError("OmpWorker.start() has not been called")
        stdin = self._proc.stdin
        if stdin is None:
            raise RuntimeError("omp stdin is closed")
        stdin.write((json.dumps(obj) + "\n").encode())
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(stdin.drain())
        task.add_done_callback(lambda t: t.exception())

    async def _shutdown(self) -> None:
        proc = self._proc
        if proc is None:
            return
        if proc.stdin is not None and not proc.stdin.is_closing():
            proc.stdin.close()
        if proc.returncode is None:
            try:
                await proc.wait()
            except Exception:
                pass
        if proc.stderr is not None:
            self._stderr += (await proc.stderr.read()).decode(errors="replace")
