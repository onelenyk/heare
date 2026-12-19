"""What a feature sees (role-gated API) and what a kind sees (KindContext)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from .context import CallContext
from .expose import Capability, Handler
from .store import Store

ROLES = frozenset({"events", "call", "time", "store"})


@dataclass
class FeatureState:
    name: str
    about: str
    path: Path
    needs: tuple[str, ...]
    secrets: tuple[str, ...] = ()
    receives: tuple[str, ...] = ()
    emits: tuple[str, ...] = ()
    disposers: list[Callable[[], None]] = field(default_factory=list)
    trouble: str | None = None

    def dispose(self) -> None:
        for dispose in reversed(self.disposers):
            try:
                dispose()
            except Exception:
                pass
        self.disposers.clear()


class FeatureApi:
    """The k handed to setup(): only the roles declared in needs."""

    def __init__(self, kernel: Any, state: FeatureState) -> None:
        self._kernel = kernel
        self._state = state

    def _need(self, role: str) -> None:
        if role not in self._state.needs:
            raise PermissionError(f"{self._state.name} did not declare role {role!r}")

    def now(self) -> float:
        self._need("time")
        return self._kernel.clock.now()

    def store(self, namespace: str = "") -> Store:
        self._need("store")
        return Store(self._kernel.backend, f"{self._state.name}/{namespace}")

    async def at(self, due: float, topic: str, data: Any,
                 *, call: CallContext | None = None) -> str:
        self._need("time")
        ctx = self._ctx(call)
        return self._kernel.timers.at(due, topic, data, owner=self._state.name, trace=ctx.trace)

    async def post(self, topic: str, data: Any, call: CallContext | None = None) -> int:
        self._need("events")
        return await self._kernel.bus.post(topic, data, ctx=self._ctx(call))

    def on(self, topic: str, handler: Handler) -> Callable[[], None]:
        self._need("events")
        dispose = self._kernel.bus.on(self._state.name, topic, handler)
        self._state.disposers.append(dispose)
        return dispose

    async def say(self, text: str, to: str, call: CallContext | None = None) -> int:
        self._need("events")
        ctx = replace(self._ctx(call), channel=to)
        return await self._kernel.bus.post(f"say.{to}", {"text": text, "channel": to}, ctx=ctx)

    async def call(self, target: str, args: dict, call: CallContext | None = None):
        self._need("call")
        return await self._kernel.bus.call(target, args, ctx=self._ctx(call))

    def _ctx(self, call: CallContext | None) -> CallContext:
        if call is not None:
            return replace(call, feature=self._state.name)
        return CallContext(trace=self._kernel.new_trace(), feature=self._state.name)


class KindContext:
    """What a kind sees: the same primitives plus the only expose door."""

    def __init__(self, kernel: Any, state: FeatureState) -> None:
        self._kernel = kernel
        self.feature = state

    def now(self) -> float:
        return self._kernel.clock.now()

    def store(self, namespace: str = "") -> Store:
        return Store(self._kernel.backend, f"{self.feature.name}/{namespace}")

    def on(self, topic: str, handler: Handler) -> Callable[[], None]:
        dispose = self._kernel.bus.on(self.feature.name, topic, handler)
        self.feature.disposers.append(dispose)
        return dispose

    def publish(self, topic: str, data: Any) -> int:
        return self._kernel.bus.publish(topic, data)

    def expose(self, name: str, handler: Handler, *, effect: str,
               timeout: float = 30.0) -> Capability:
        if not name.startswith(f"{self.feature.name}."):
            raise ValueError(f"{name!r} must start with {self.feature.name + '.'!r}")
        capability = Capability(
            name=name, owner=self.feature.name, effect=effect,
            timeout=float(timeout), handler=handler,
        )
        self._kernel.caps.add(capability)
        self.feature.disposers.append(lambda: self._kernel.caps.remove(name))
        return capability
