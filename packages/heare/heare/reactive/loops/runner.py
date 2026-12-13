"""Auto-discovering runner for parallel background ``LoopSpec`` workers."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
import pkgutil
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

from heare.core.state import State
from heare.reactive.loops.spec import (
    InMemorySessionNotes,
    LoopSpec,
    MessageDict,
    SessionNotes,
)

logger = logging.getLogger("heare.reactive.loops")
_SKIP_MODULES = frozenset({"__init__", "runner", "spec"})

SteerCallback = Callable[[], Awaitable[str | None]]
AnnounceCallback = Callable[[LoopSpec, str], Awaitable[None]]

_Executor2 = Callable[[LoopSpec, list[MessageDict]], Awaitable[str]]
_Executor3 = Callable[[LoopSpec, list[MessageDict], SteerCallback | None], Awaitable[str]]


class _KwSteerExecutor(Protocol):
    def __call__(
        self,
        spec: LoopSpec,
        messages: list[MessageDict],
        *,
        steer: SteerCallback | None = None,
    ) -> Awaitable[str]: ...


LoopExecutor = _Executor2 | _Executor3 | _KwSteerExecutor


def discover_loops() -> dict[str, LoopSpec]:
    """Auto-discover all ``LOOPS: tuple[LoopSpec, ...]`` in ``heare.reactive.loops``."""
    specs: dict[str, LoopSpec] = {}
    pkg_dir = Path(__file__).parent
    for mod_info in sorted(pkgutil.iter_modules([str(pkg_dir)]), key=lambda m: m.name):
        if mod_info.name in _SKIP_MODULES:
            continue
        mod = importlib.import_module(f"heare.reactive.loops.{mod_info.name}")
        for spec in getattr(mod, "LOOPS", ()):
            if spec.name in specs:
                raise ValueError(f"Duplicate loop spec '{spec.name}' in {mod_info.name}")
            specs[spec.name] = spec
    return specs


@dataclass
class _RuntimeContext:
    session_id: str
    epoch: int
    notes: SessionNotes
    _history_provider: Callable[[int], list[MessageDict]]

    def recent_messages(self, limit: int = 12) -> list[MessageDict]:
        return self._history_provider(limit)


class LoopRunner:
    """Runs isolated background ``LoopSpec`` workers over session events."""

    def __init__(
        self,
        *,
        state: State,
        execute: LoopExecutor,
        history: Callable[[int], list[MessageDict]],
        session_id: Callable[[], str] = lambda: "default",
        notes: InMemorySessionNotes | None = None,
        loops: dict[str, LoopSpec] | None = None,
        now: Callable[[], float] = time.monotonic,
        announce: AnnounceCallback | None = None,
    ) -> None:
        self._state = state
        self._execute = execute
        self._history = history
        self._session_id = session_id
        self.notes = notes if notes is not None else InMemorySessionNotes()
        self._loops = loops if loops is not None else discover_loops()
        self._now = now
        self._announce = announce
        self._last_run: dict[str, float] = {}
        self._pending: dict[str, asyncio.Task[None]] = {}
        self._active: dict[str, asyncio.Task[Any]] = {}
        self._steer_queues: dict[str, deque[str]] = {}

    @property
    def loops(self) -> dict[str, LoopSpec]:
        return dict(self._loops)

    def _make_steer_callback(self, spec: LoopSpec) -> SteerCallback | None:
        if not spec.steer_on_heard:
            return None
        queue = self._steer_queues.setdefault(spec.name, deque())

        async def _drain() -> str | None:
            if not queue:
                return None
            parts = list(queue)
            queue.clear()
            return "\n".join(parts)

        return _drain

    async def _call_execute(
        self,
        spec: LoopSpec,
        messages: list[MessageDict],
        steer: SteerCallback | None,
    ) -> str:
        try:
            sig = inspect.signature(self._execute)
        except (TypeError, ValueError):
            return await cast(_Executor2, self._execute)(spec, messages)

        params = list(sig.parameters.values())
        steer_param = sig.parameters.get("steer")
        if steer_param is not None and steer_param.kind == inspect.Parameter.KEYWORD_ONLY:
            return await cast(_KwSteerExecutor, self._execute)(spec, messages, steer=steer)
        if any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params):
            return await cast(_Executor3, self._execute)(spec, messages, steer)
        positional = [
            p
            for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        if len(positional) >= 3:
            return await cast(_Executor3, self._execute)(spec, messages, steer)
        if steer_param is not None:
            return await cast(_KwSteerExecutor, self._execute)(spec, messages, steer=steer)
        return await cast(_Executor2, self._execute)(spec, messages)

    async def trigger_once(self, spec: LoopSpec, *, epoch: int | None = None) -> str | None:
        """Execute one background loop iteration and store its note if fresh."""
        active_epoch = self.notes.epoch if epoch is None else epoch
        ctx = _RuntimeContext(
            session_id=self._session_id(),
            epoch=active_epoch,
            notes=self.notes,
            _history_provider=self._history,
        )
        if spec.should_run is not None and not spec.should_run(ctx):
            return None

        messages: list[MessageDict] = [
            {"role": "system", "content": spec.system_prompt},
            *ctx.recent_messages(spec.history_limit),
        ]
        if messages[-1].get("role") != "user":
            messages.append({"role": "user", "content": "Review the latest exchange above."})
        current = asyncio.current_task()
        if current is not None:
            self._active[spec.name] = current
        steer_cb = self._make_steer_callback(spec)
        cancelled = False
        try:
            raw = (await self._call_execute(spec, messages, steer_cb)).strip()
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception:
            logger.exception("background loop %s failed", spec.name)
            return None
        finally:
            if current is not None and self._active.get(spec.name) is current:
                self._active.pop(spec.name, None)
                remaining = self._steer_queues.pop(spec.name, None)
                if not cancelled and remaining:
                    self._schedule(spec, self.notes.epoch)

        if not raw or raw.upper() == spec.silent_token.upper():
            return None
        if raw.upper().startswith(spec.silent_token.upper()):
            return None

        self._last_run[spec.name] = self._now()

        note_epoch = self.notes.epoch if spec.steer_on_heard else active_epoch
        if spec.on_result is not None:
            await spec.on_result(raw, ctx)
        else:
            self.notes.set_note(spec.name, raw, epoch=note_epoch)

        if spec.announce and self._announce is not None:
            try:
                await self._announce(spec, raw)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("announce callback failed for %s", spec.name)
        return raw

    def _schedule(self, spec: LoopSpec, epoch: int) -> None:
        existing = self._pending.get(spec.name)
        if existing is not None and not existing.done():
            existing.cancel()

        async def _debounced() -> None:
            try:
                if spec.debounce_s > 0:
                    await asyncio.sleep(spec.debounce_s)
                if epoch != self.notes.epoch:
                    return
                last = self._last_run.get(spec.name, -1e9)
                if self._now() - last < spec.cooldown_s:
                    return
                await self.trigger_once(spec, epoch=epoch)
            except asyncio.CancelledError:
                return
            finally:
                if self._pending.get(spec.name) is asyncio.current_task():
                    self._pending.pop(spec.name, None)

        self._pending[spec.name] = asyncio.create_task(_debounced())

    def _extract_heard_text(self, event: Any) -> str:
        data = getattr(event, "data", None)
        if isinstance(data, dict):
            text = str(data.get("text") or "").strip()
            if text:
                return text
        for msg in reversed(self._history(4)):
            if msg.get("role") == "user":
                return str(msg.get("content") or "").strip()
        return ""

    def _cancel_tasks_sync(self) -> list[asyncio.Task[Any]]:
        current = asyncio.current_task()
        tasks: list[asyncio.Task[Any]] = []
        seen: set[int] = set()
        for task in (*self._pending.values(), *self._active.values()):
            if id(task) in seen:
                continue
            seen.add(id(task))
            if not task.done() and task is not current and task.cancel():
                tasks.append(task)
        self._pending.clear()
        self._active.clear()
        self._steer_queues.clear()
        return tasks

    async def stop_all(self) -> int:
        """Cancel all pending and active background loop tasks."""
        tasks = self._cancel_tasks_sync()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        return len(tasks)

    async def run(self) -> None:
        """Listen to ``State`` events and dispatch matching background loops."""
        reader: asyncio.Queue[Any] = self._state.subscribe()
        try:
            while True:
                event = await reader.get()
                kind = getattr(event, "kind", "")
                if kind not in ("heard", "said"):
                    continue
                if kind == "said":
                    data = getattr(event, "data", None)
                    if isinstance(data, dict) and data.get("channel") == "loops":
                        continue
                if kind == "heard":
                    epoch = self.notes.bump_epoch()
                else:
                    epoch = self.notes.epoch
                for spec in self._loops.values():
                    if kind not in spec.triggers:
                        continue
                    if kind == "heard" and spec.steer_on_heard:
                        active = self._active.get(spec.name)
                        if active is not None and not active.done():
                            text = self._extract_heard_text(event)
                            if text:
                                self._steer_queues.setdefault(spec.name, deque()).append(text)
                            continue
                    self._schedule(spec, epoch)
        except asyncio.CancelledError:
            self._cancel_tasks_sync()
            raise
        finally:
            self._state.unsubscribe(reader)
