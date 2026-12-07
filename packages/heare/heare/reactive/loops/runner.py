"""Auto-discovering runner for parallel background ``LoopSpec`` workers."""

from __future__ import annotations

import asyncio
import importlib
import logging
import pkgutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from heare.core.state import State
from heare.reactive.loops.spec import (
    InMemorySessionNotes,
    LoopSpec,
    MessageDict,
    SessionNotes,
)

logger = logging.getLogger("heare.reactive.loops")
_SKIP_MODULES = frozenset({"__init__", "runner", "spec"})

LoopExecutor = Callable[[LoopSpec, list[MessageDict]], Awaitable[str]]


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
    ) -> None:
        self._state = state
        self._execute = execute
        self._history = history
        self._session_id = session_id
        self.notes = notes if notes is not None else InMemorySessionNotes()
        self._loops = loops if loops is not None else discover_loops()
        self._now = now
        self._last_run: dict[str, float] = {}
        self._pending: dict[str, asyncio.Task[None]] = {}

    @property
    def loops(self) -> dict[str, LoopSpec]:
        return dict(self._loops)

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
            *ctx.recent_messages(12),
        ]
        try:
            raw = (await self._execute(spec, messages)).strip()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("background loop %s failed", spec.name)
            return None

        if not raw or raw.upper() == spec.silent_token.upper():
            return None
        if raw.upper().startswith(spec.silent_token.upper()):
            return None

        if spec.on_result is not None:
            await spec.on_result(raw, ctx)
            return raw

        self.notes.set_note(spec.name, raw, epoch=active_epoch)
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
                self._last_run[spec.name] = self._now()
                await self.trigger_once(spec, epoch=epoch)
            except asyncio.CancelledError:
                return

        self._pending[spec.name] = asyncio.create_task(_debounced())

    async def run(self) -> None:
        """Listen to ``State`` events and dispatch matching background loops."""
        reader: asyncio.Queue[Any] = self._state.subscribe()
        try:
            while True:
                event = await reader.get()
                kind = getattr(event, "kind", "")
                if kind not in ("heard", "said"):
                    continue
                if kind == "heard":
                    epoch = self.notes.bump_epoch()
                else:
                    epoch = self.notes.epoch
                for spec in self._loops.values():
                    if kind in spec.triggers:
                        self._schedule(spec, epoch)
        except asyncio.CancelledError:
            for task in self._pending.values():
                if not task.done():
                    task.cancel()
            raise
        finally:
            self._state.unsubscribe(reader)
