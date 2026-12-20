"""Process lifecycle for plugin channels: spawn, watch, restart, stop."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
from dataclasses import dataclass
from typing import Any, Callable

logger = logging.getLogger("heare.plugins.process")

RESTART_POLICIES = ("never", "on-failure", "always")
STATES = ("stopped", "running", "starting", "restarting", "failed")


async def _default_spawn(
    command: list[str],
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
) -> Any:
    return await asyncio.create_subprocess_exec(
        command[0],
        *command[1:],
        cwd=cwd,
        env=env,
    )


@dataclass
class _Entry:
    name: str
    feature: str
    command: list[str]
    cwd: str | None
    env: dict[str, str]
    restart: str
    backoff: float
    stop_timeout: float
    state: str = "stopped"
    pid: int | None = None
    restarts: int = 0
    error: str | None = None
    handle: Any = None
    task: asyncio.Task[None] | None = None
    generation: int = 0


def _positive_float(value: Any, field: str, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or value <= 0
    ):
        raise ValueError(
            f"process {name!r}: {field!r} must be a positive number"
        )
    return float(value)


class ProcessSupervisor:
    """Owns declared processes and keeps their lifecycle state coherent."""

    def __init__(
        self,
        *,
        spawn: Callable[..., Any] | None = None,
        on_change: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self._spawn = spawn or _default_spawn
        self._on_change = on_change
        self._entries: dict[str, _Entry] = {}

    def declare(self, spec: dict[str, Any]) -> None:
        if not isinstance(spec, dict):
            raise ValueError("process declaration must be a dict")
        feature = spec.get("feature")
        name = spec.get("name")
        if feature is None:
            feature = name
        if name is None:
            name = feature
        if not isinstance(name, str) or not name.strip():
            raise ValueError(
                "process declaration needs a non-empty 'feature' name"
            )
        if not isinstance(feature, str) or feature != name:
            raise ValueError(
                "process 'feature' and 'name' must be the same string"
            )

        command = spec.get("command")
        if not isinstance(command, (list, tuple)) or not command:
            raise ValueError(
                f"process {name!r}: 'command' must be a non-empty list "
                "of strings"
            )
        if any(not isinstance(part, str) for part in command):
            raise ValueError(
                f"process {name!r}: 'command' must contain only strings"
            )
        if not command[0]:
            raise ValueError(
                f"process {name!r}: 'command' must not start with an "
                "empty string"
            )

        cwd = spec.get("cwd")
        if cwd is not None and not isinstance(cwd, str):
            raise ValueError(
                f"process {name!r}: 'cwd' must be a string or None"
            )

        raw_env = spec.get("env")
        if raw_env is None:
            env: dict[str, str] = {}
        elif not isinstance(raw_env, dict):
            raise ValueError(
                f"process {name!r}: 'env' must be a dict of strings"
            )
        else:
            for key, value in raw_env.items():
                if not isinstance(key, str) or not isinstance(value, str):
                    raise ValueError(
                        f"process {name!r}: 'env' must be a dict of strings"
                    )
            env = dict(raw_env)

        restart = spec.get("restart", "never")
        if restart not in RESTART_POLICIES:
            raise ValueError(
                f"process {name!r}: 'restart' must be one of "
                f"{', '.join(RESTART_POLICIES)}"
            )
        backoff = _positive_float(spec.get("backoff", 1.0), "backoff", name)
        stop_timeout = _positive_float(
            spec.get("stop_timeout", 5.0), "stop_timeout", name
        )

        existing = self._entries.get(name)
        if existing is not None and existing.task is not None and (
            not existing.task.done()
        ):
            raise RuntimeError(f"process {name!r} is still active")
        self._entries[name] = _Entry(
            name=name,
            feature=feature,
            command=list(command),
            cwd=cwd,
            env=env,
            restart=restart,
            backoff=backoff,
            stop_timeout=stop_timeout,
        )

    async def start(self, name: str) -> bool:
        entry = self._entry(name)
        if entry.task is not None and not entry.task.done():
            return False
        entry.generation += 1
        generation = entry.generation
        entry.error = None
        entry.pid = None
        entry.handle = None
        ready: asyncio.Future[bool] = (
            asyncio.get_running_loop().create_future()
        )
        entry.task = asyncio.create_task(
            self._run(entry, generation, ready)
        )
        return await ready

    async def stop(self, name: str) -> bool:
        entry = self._entry(name)
        if not self._is_active(entry):
            return False
        entry.generation += 1
        handle = entry.handle
        task = entry.task
        entry.task = None
        entry.handle = None
        entry.pid = None
        if handle is not None:
            await self._terminate(handle, entry.stop_timeout)
            if task is not None and not task.done():
                task.cancel()
            if task is not None:
                await asyncio.gather(task, return_exceptions=True)
        elif task is not None and not task.done():
            if entry.state == "starting":
                # Let an in-flight spawn observe the new generation and
                # terminate its own handle instead of leaking it.
                await asyncio.gather(task, return_exceptions=True)
            else:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        elif task is not None:
            await asyncio.gather(task, return_exceptions=True)
        entry.error = None
        entry.state = "stopped"
        self._notify(entry)
        return True

    async def restart(self, name: str) -> bool:
        self._entry(name)
        await self.stop(name)
        return await self.start(name)

    def status(self) -> dict[str, dict[str, Any]]:
        return {
            name: self._snapshot(entry)
            for name, entry in self._entries.items()
        }

    async def stop_all(self) -> None:
        names = list(self._entries)
        if names:
            await asyncio.gather(*(self.stop(name) for name in names))

    async def forget(self, name: str) -> None:
        """Stop a process and remove its declaration (for a removed feature)."""
        if name not in self._entries:
            return
        await self.stop(name)
        self._entries.pop(name, None)


    def _entry(self, name: str) -> _Entry:
        try:
            return self._entries[name]
        except KeyError:
            raise KeyError(name) from None

    def _is_active(self, entry: _Entry) -> bool:
        if entry.state in ("running", "starting", "restarting"):
            return True
        return entry.task is not None and not entry.task.done()

    def _snapshot(self, entry: _Entry) -> dict[str, Any]:
        return {
            "name": entry.name,
            "feature": entry.feature,
            "command": list(entry.command),
            "state": entry.state,
            "pid": entry.pid,
            "restarts": entry.restarts,
            "error": entry.error,
        }

    def _notify(self, entry: _Entry) -> None:
        callback = self._on_change
        if callback is None:
            return
        snapshot = self._snapshot(entry)
        try:
            result = callback(snapshot)
        except Exception:
            logger.exception("process change callback failed for %s", entry.name)
            return
        if inspect.isawaitable(result):
            asyncio.ensure_future(result)

    async def _run(
        self,
        entry: _Entry,
        generation: int,
        ready: asyncio.Future[bool],
    ) -> None:
        first = True
        try:
            while True:
                entry.state = "starting"
                entry.pid = None
                entry.handle = None
                self._notify(entry)
                try:
                    handle = await self._spawn(
                        list(entry.command),
                        cwd=entry.cwd,
                        env=dict(entry.env) if entry.env else None,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if entry.generation != generation:
                        return
                    entry.error = str(exc) or type(exc).__name__
                    entry.state = "failed"
                    self._notify(entry)
                    if first and not ready.done():
                        ready.set_result(False)
                        first = False
                    if entry.restart == "never":
                        return
                    if not await self._wait_restart(entry, generation):
                        return
                    continue

                if entry.generation != generation:
                    await self._terminate(handle, entry.stop_timeout)
                    return
                entry.handle = handle
                entry.pid = handle.pid
                entry.state = "running"
                entry.error = None
                self._notify(entry)
                if first:
                    if not ready.done():
                        ready.set_result(True)
                    first = False

                returncode = await handle.wait()
                if entry.generation != generation:
                    return
                entry.handle = None
                entry.pid = None
                if returncode is None:
                    returncode = 0
                if returncode == 0:
                    entry.error = None
                else:
                    entry.error = f"exited with code {returncode}"
                should_restart = (
                    entry.restart == "always"
                    or (
                        entry.restart == "on-failure"
                        and returncode != 0
                    )
                )
                if not should_restart:
                    entry.state = (
                        "failed" if returncode != 0 else "stopped"
                    )
                    self._notify(entry)
                    return
                if not await self._wait_restart(entry, generation):
                    return
        finally:
            if not ready.done():
                ready.set_result(False)

    async def _wait_restart(
        self, entry: _Entry, generation: int
    ) -> bool:
        entry.state = "restarting"
        entry.restarts += 1
        self._notify(entry)
        try:
            await asyncio.sleep(entry.backoff)
        except asyncio.CancelledError:
            raise
        return entry.generation == generation

    async def _terminate(self, handle: Any, timeout: float) -> None:
        with contextlib.suppress(ProcessLookupError, OSError):
            handle.terminate()
        try:
            await asyncio.wait_for(handle.wait(), timeout)
            return
        except TimeoutError:
            pass
        with contextlib.suppress(ProcessLookupError, OSError):
            handle.kill()
        await handle.wait()
