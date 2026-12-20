"""The kernel: one bus, one expose door, persistent timers, a feature loader.

It knows no feature and no section by name.  Everything that may be called
from outside goes through ``caps`` (``Exposed``) and the gate; everything
that happens goes through the bus (FIFO per owner, one consumer each).
"""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import logging
import re
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from heare.plugins.adapters import (
    Approver, Clock, DenyAll, MemoryBackend, StoreBackend, SystemClock,
)
from heare.plugins.context import (
    ApprovalRequest,
    CallContext,
    CallResult,
    Failed,
    Failure,
    Handler,
    Ok,
)
from heare.plugins.channels import Channels
from heare.plugins.kinds import attach_declaration
from heare.plugins.scope import (
    ROLES,
    Capability,
    FeatureApi,
    FeatureState,
    KindContext,
)

logger = logging.getLogger("heare.plugins")

_FEATURE_NAME = re.compile(r"^[a-z][a-z0-9_]{1,48}$")
_SCHEDULE_KEY = "__schedule__"
# Topics owned by the fixed surfaces: a feature may emit them without a subscriber.
_SURFACE_EXACT = frozenset({"heard"})
_SURFACE_PREFIXES = (
    "say.", "control.", "received.", "model.", "page.", "state.",
)


def _is_surface_topic(topic: str) -> bool:
    return topic in _SURFACE_EXACT or topic.startswith(_SURFACE_PREFIXES)


@dataclass(frozen=True)
class _Item:
    topic: str
    data: Any
    ctx: CallContext
    handler: Handler


class Bus:
    """Event delivery: fire-and-forget posts plus request/response calls."""

    def __init__(self, kernel: "Kernel") -> None:
        self._kernel = kernel
        self._subs: dict[str, list[tuple[str, Handler]]] = {}
        self._queues: dict[str, asyncio.Queue[_Item]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._open = False
        self.unmatched: list[tuple[str, str]] = []

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self) -> None:
        self._open = True

    def topics(self) -> set[str]:
        return set(self._subs)

    def on(self, owner: str, topic: str, handler: Handler) -> Callable[[], None]:
        if not topic:
            raise ValueError("topic must not be empty")
        entry = (owner, handler)
        self._subs.setdefault(topic, []).append(entry)
        self._ensure_mailbox(owner)

        def dispose() -> None:
            current = self._subs.get(topic)
            if not current:
                return
            try:
                current.remove(entry)
            except ValueError:
                return
            if not current:
                self._subs.pop(topic, None)

        return dispose

    def _ensure_mailbox(self, owner: str) -> asyncio.Queue[_Item]:
        queue = self._queues.get(owner)
        if queue is not None:
            return queue
        queue = asyncio.Queue()
        self._queues[owner] = queue
        task = asyncio.create_task(self._drain(owner, queue))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return queue

    async def _drain(self, owner: str, queue: asyncio.Queue[_Item]) -> None:
        while True:
            item = await queue.get()
            try:
                result = item.handler(item.ctx, item.data)
                if inspect.isawaitable(result):
                    await result
            except asyncio.CancelledError:
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    raise
                self._kernel.mark_trouble(owner, RuntimeError("handler cancelled"))
            except Exception as exc:
                self._kernel.mark_trouble(owner, exc)

    def publish(self, topic: str, data: Any) -> int:
        """Fan-out for catalogs and panels; each subscriber gets a fresh trace."""
        subs = list(self._subs.get(topic, ()))
        for owner, handler in subs:
            ctx = CallContext(trace=self._kernel.new_trace(), feature=owner)
            self._ensure_mailbox(owner).put_nowait(_Item(topic, data, ctx, handler))
        return len(subs)

    async def post(self, topic: str, data: Any, *, ctx: CallContext) -> int:
        if not self._open:
            raise RuntimeError("the kernel is not ready")
        subs = list(self._subs.get(topic, ()))
        if not subs:
            self.unmatched.append((topic, ctx.trace))
        for owner, handler in subs:
            child = replace(ctx, feature=owner)
            self._ensure_mailbox(owner).put_nowait(_Item(topic, data, child, handler))
        return len(subs)

    async def call(self, target: str, args: Any, *, ctx: CallContext) -> CallResult:
        if not self._open:
            return Failed(Failure.UNAVAILABLE, target)
        cap = self._kernel.caps.get(target)
        if cap is None:
            return Failed(Failure.UNAVAILABLE, target)
        if cap.effect != "local" and not await self._kernel.allow(cap, args, ctx):
            return Failed(Failure.DENIED, target)
        if not self._open or self._kernel.caps.get(target) is not cap:
            return Failed(Failure.CANCELLED, target)
        payload = args if isinstance(args, dict) else {}
        return await self._kernel.invoke(cap, payload, replace(ctx, feature=cap.owner))

    async def close(self) -> None:
        self._open = False
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        self._queues.clear()


class Timers:
    """Persistent timers: rows in a schedule, re-armed after a restart."""

    def __init__(self, kernel: "Kernel") -> None:
        self._kernel = kernel
        self._ids = 0
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._stopped = False

    def _rows(self) -> list[dict]:
        data = self._kernel.backend.load(_SCHEDULE_KEY)
        rows = data.get("rows")
        return list(rows) if isinstance(rows, list) else []

    def _save(self, rows: list[dict]) -> None:
        self._kernel.backend.save(_SCHEDULE_KEY, {"rows": rows})

    def at(self, due: float, topic: str, data: Any, *, owner: str, trace: str) -> str:
        rows = self._rows()
        existing = [
            int(str(row.get("id", ""))[6:]) for row in rows
            if str(row.get("id", "")).startswith("timer-")
            and str(row.get("id", ""))[6:].isdigit()
        ]
        self._ids = max([self._ids, *existing]) + 1
        row = {
            "id": f"timer-{self._ids}",
            "owner": owner,
            "due": float(due),
            "topic": topic,
            "data": data,
            "trace": trace,
        }
        rows.append(row)
        self._save(rows)
        self._wake.set()
        return row["id"]

    def pending(self, owner: str | None = None) -> list[dict]:
        return [r for r in self._rows() if owner is None or r["owner"] == owner]

    def cancel_owner(self, owner: str) -> None:
        rows = self._rows()
        kept = [row for row in rows if row.get("owner") != owner]
        if len(kept) != len(rows):
            self._save(kept)

    def rearm(self) -> None:
        if self._task is None or self._task.done():
            self._stopped = False
            self._task = asyncio.create_task(self._loop())

    async def _wait(self, delay: float) -> bool:
        """True when the delay elapsed; False when a new timer woke us early."""
        sleeper = asyncio.create_task(self._kernel.clock.sleep(delay))
        waker = asyncio.create_task(self._wake.wait())
        done: set[asyncio.Task[Any]] = set()
        try:
            done, _ = await asyncio.wait({sleeper, waker},
                                         return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (sleeper, waker):
                if not task.done():
                    task.cancel()
            await asyncio.gather(sleeper, waker, return_exceptions=True)
        self._wake.clear()
        return sleeper in done

    async def _loop(self) -> None:
        while not self._stopped:
            rows = sorted(self._rows(), key=lambda r: r["due"])
            if not rows:
                await self._wake.wait()
                self._wake.clear()
                continue
            delay = max(0.0, float(rows[0]["due"]) - self._kernel.clock.now())
            if delay > 0 and not await self._wait(delay):
                continue
            now = self._kernel.clock.now()
            rows = self._rows()
            due = sorted((r for r in rows if r["due"] <= now), key=lambda r: r["due"])
            if not due:
                continue
            self._save([r for r in rows if r["due"] > now])  # marked before firing
            for row in due:
                ctx = CallContext(trace=row["trace"], feature=row["owner"])
                await self._kernel.bus.post(row["topic"], row["data"], ctx=ctx)

    async def stop(self) -> None:
        self._stopped = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None


class Kernel:
    def __init__(self, *, clock: Clock | None = None,
                 backend: StoreBackend | None = None,
                 approver: Approver | None = None,
                 services: dict[str, Any] | None = None) -> None:
        self.clock: Clock = clock if clock is not None else SystemClock()
        self.backend: StoreBackend = backend if backend is not None else MemoryBackend()
        self._approver = approver if approver is not None else DenyAll()
        # The assembly fills this mapping after constructing the kernel
        # (sessions and other surfaces exist only once the app is built).
        self.services: dict[str, Any] = (
            services if isinstance(services, dict) else dict(services or {})
        )
        self.channels = Channels(self)
        self.services.setdefault("channels", self.channels)
        self.caps: dict[str, Capability] = {}
        self.hooks: dict[str, list[tuple[str, Handler]]] = {}
        self.bus = Bus(self)
        self.timers = Timers(self)
        self.features: dict[str, FeatureState] = {}
        self._trace_n = 0
        self._module_n = 0
        self._booted = False

    def new_trace(self) -> str:
        self._trace_n += 1
        return f"tr-{self._trace_n}"

    def mark_trouble(self, feature: str, exc: BaseException) -> None:
        state = self.features.get(feature)
        if state is not None:
            state.trouble = f"{type(exc).__name__}: {exc}"

    async def allow(self, cap: Capability, args: Any, ctx: CallContext) -> bool:
        request = ApprovalRequest(cap.name, cap.owner, cap.effect, args, ctx)
        try:
            return bool(await self._approver.allow(request))
        except Exception:
            logger.exception("approver failed for %s", cap.name)
            return False

    def add_cap(self, cap: Capability) -> Capability:
        previous = self.caps.get(cap.name)
        if previous is not None:
            raise ValueError(f"{cap.name!r} already belongs to {previous.owner!r}")
        self.caps[cap.name] = cap
        return cap

    def remove_cap(self, name: str) -> None:
        self.caps.pop(name, None)

    def capability_names(self) -> list[str]:
        return sorted(self.caps)

    def capability_owners(self) -> dict[str, str]:
        return {name: cap.owner for name, cap in self.caps.items()}

    def add_hook(self, owner: str, event: str, handler: Handler) -> Callable[[], None]:
        entry = (owner, handler)
        self.hooks.setdefault(event, []).append(entry)

        def dispose() -> None:
            current = self.hooks.get(event)
            if not current:
                return
            try:
                current.remove(entry)
            except ValueError:
                return
            if not current:
                self.hooks.pop(event, None)

        return dispose

    async def fire_hook(self, event: str, data: Any) -> int:
        """Run every handler registered for an assembly-level event."""
        entries = list(self.hooks.get(event, ()))
        for owner, handler in entries:
            ctx = CallContext(trace=self.new_trace(), feature=owner)
            try:
                result = handler(ctx, data)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                self.mark_trouble(owner, exc)
                logger.exception("hook %s failed in %s", event, owner)
        return len(entries)

    def on(self, topic: str, handler: Handler, *,
           owner: str = "surface") -> Callable[[], None]:
        return self.bus.on(owner, topic, handler)

    async def post(self, topic: str, data: Any, *,
                   ctx: CallContext | None = None) -> int:
        ctx = ctx or CallContext(trace=self.new_trace())
        return await self.bus.post(topic, data, ctx=ctx)

    async def call(self, target: str, args: Any, *,
                   ctx: CallContext | None = None) -> CallResult:
        ctx = ctx or CallContext(trace=self.new_trace())
        return await self.bus.call(target, args, ctx=ctx)

    async def invoke(self, cap: Capability, args: dict, ctx: CallContext) -> CallResult:
        try:
            async with asyncio.timeout(cap.timeout):
                value = cap.handler(ctx, args)
                if inspect.isawaitable(value):
                    value = await value
            return Ok(value)
        except TimeoutError:
            return Failed(Failure.TIMEOUT,
                          f"{cap.name} did not answer in {cap.timeout}s")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.mark_trouble(cap.owner, exc)
            return Failed(Failure.ERROR, str(exc) or type(exc).__name__)

    async def load_feature(self, directory: Path) -> FeatureState:
        """Load one feature folder into a running (or booting) kernel."""
        entry = Path(directory)
        state = await self._start(entry, entry / "feature.py")
        self.features[state.name] = state
        try:
            self._check_emits()
        except BaseException:
            self.features.pop(state.name, None)
            state.dispose()
            self.timers.cancel_owner(state.name)
            self.channels.remove_feature(state.name)
            raise
        return state

    def unload_feature(self, name: str) -> bool:
        """Dispose one feature and everything it registered."""
        state = self.features.pop(name, None)
        if state is None:
            return False
        state.dispose()
        self.timers.cancel_owner(name)
        self.channels.remove_feature(name)
        return True

    async def boot(self, *, features_dir: Path) -> None:
        if self._booted:
            raise RuntimeError("already booted")
        directory = Path(features_dir)
        started: list[FeatureState] = []
        try:
            if directory.is_dir():
                for entry in sorted(directory.iterdir()):
                    module_path = entry / "feature.py"
                    if not entry.is_dir() or not module_path.is_file():
                        continue
                    state = await self._start(entry, module_path)
                    started.append(state)
                    self.features[state.name] = state
            self._check_emits()
        except BaseException:
            for state in reversed(started):
                state.dispose()
                self.timers.cancel_owner(state.name)
            self.features.clear()
            await self.bus.close()
            raise
        self._booted = True
        self.timers.rearm()
        self.bus.open()


    def _load_module(self, path: Path) -> Any:
        self._module_n += 1
        name = f"_heare_feature_{path.parent.name}_{self._module_n}"
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise ValueError(f"cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module

    async def _start(self, directory: Path, module_path: Path) -> FeatureState:
        module = self._load_module(module_path)
        feature_name = str(getattr(module, "NAME", directory.name))
        if not _FEATURE_NAME.fullmatch(feature_name):
            raise ValueError(f"{module_path}: bad feature name {feature_name!r}")
        if feature_name in self.features:
            raise ValueError(f"feature {feature_name!r} is declared twice")
        about = str(getattr(module, "ABOUT", ""))
        needs = tuple(str(need) for need in getattr(module, "NEEDS", ()))
        unknown = set(needs) - ROLES - set(self.services)
        if unknown:
            raise ValueError(f"{module_path}: unknown needs {sorted(unknown)}")
        setup = getattr(module, "setup", None)
        if not callable(setup):
            raise ValueError(f"{module_path}: define setup(k)")
        state = FeatureState(name=feature_name, about=about, path=directory, needs=needs)
        try:
            declaration = setup(FeatureApi(self, state))
            if inspect.isawaitable(declaration):
                declaration = await declaration
            attach_declaration(state, lambda: KindContext(self, state), declaration)
        except BaseException:
            state.dispose()
            self.timers.cancel_owner(state.name)
            raise
        return state

    def _check_emits(self) -> None:
        known = self.bus.topics()
        for state in self.features.values():
            for topic in state.emits:
                if _is_surface_topic(topic):
                    continue
                if not topic.startswith(f"{state.name}."):
                    raise ValueError(
                        f"{state.name}: emits {topic!r} outside its namespace")
                if topic not in known:
                    raise ValueError(f"{state.name}: emits {topic!r} but nobody listens")

    async def stop(self) -> None:
        self._booted = False
        for state in reversed(list(self.features.values())):
            state.dispose()
        self.features.clear()
        await self.timers.stop()
        await self.bus.close()
