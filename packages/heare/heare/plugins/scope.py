"""What a feature and a section handler see: the role-gated API and the
single expose door through which anything outside may call their code."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from heare.plugins.adapters import StoreBackend
from heare.plugins.channels import CHANNEL_PREFIXES
from heare.plugins.context import CallContext, CallResult, Handler

ROLES = frozenset({"call", "events", "store", "time"})
EFFECTS = ("local", "change", "exec")


@dataclass(frozen=True)
class Capability:
    name: str
    owner: str
    effect: str
    timeout: float
    handler: Handler


@dataclass
class FeatureState:
    name: str
    about: str
    path: Path
    needs: tuple[str, ...]
    emits: tuple[str, ...] = ()
    receives: tuple[str, ...] = ()
    disposers: list[Callable[[], None]] = field(default_factory=list)
    trouble: str | None = None

    def dispose(self) -> None:
        for dispose in reversed(self.disposers):
            try:
                dispose()
            except Exception:
                pass
        self.disposers.clear()


class Store:
    """Per-feature namespaced storage; one backend key per namespace."""

    def __init__(self, backend: StoreBackend, key: str) -> None:
        self._backend = backend
        self._key = key

    def _load(self) -> dict[str, Any]:
        # Always read the backend: two handles on one namespace must not
        # overwrite each other's writes with a stale cache.
        return self._backend.load(self._key)

    async def put(self, key: str, value: Any) -> None:
        data = self._load()
        data[key] = copy.deepcopy(value)
        self._backend.save(self._key, data)

    async def get(self, key: str, default: Any = None) -> Any:
        return copy.deepcopy(self._load().get(key, default))

    async def all(self) -> dict[str, Any]:
        return copy.deepcopy(self._load())

    async def remove(self, key: str) -> None:
        data = self._load()
        if key in data:
            del data[key]
            self._backend.save(self._key, data)


class FeatureApi:
    """The k handed to setup(): only the roles named in NEEDS work."""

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
        return self._kernel.timers.at(due, topic, data,
                                      owner=self._state.name, trace=ctx.trace)

    def _own(self, topic: str) -> bool:
        return topic.startswith(f"{self._state.name}.")

    def _may_listen(self, topic: str) -> bool:
        return (
            self._own(topic)
            or topic == "heard"
            or topic.startswith(CHANNEL_PREFIXES)
        )

    async def post(self, topic: str, data: Any, *,
                   call: CallContext | None = None) -> int:
        self._need("events")
        if not self._own(topic):
            raise PermissionError(
                f"{self._state.name} may only post its own topics, not {topic!r}")
        return await self._kernel.bus.post(topic, data, ctx=self._ctx(call))

    def on(self, topic: str, handler: Handler) -> Callable[[], None]:
        self._need("events")
        if not self._may_listen(topic):
            raise PermissionError(
                f"{self._state.name} may not listen to {topic!r}")
        dispose = self._kernel.bus.on(self._state.name, topic, handler)
        self._state.disposers.append(dispose)
        return dispose

    async def say(self, text: str, to: str, *,
                  call: CallContext | None = None) -> int:
        self._need("events")
        runtime = getattr(self._kernel, "channels", None)
        if runtime is not None and to in runtime:
            return await runtime.say(to, text, call=self._ctx(call))
        ctx = replace(self._ctx(call), channel=to)
        return await self._kernel.bus.post(
            f"say.{to}", {"text": text, "channel": to}, ctx=ctx)

    def service(self, name: str) -> Any:
        """A named provider the assembly wired into the kernel (e.g. sessions)."""
        self._need(name)
        if name in ROLES:
            raise ValueError(f"{name!r} is a built-in role, not a service")
        provider = self._kernel.services.get(name)
        if provider is None:
            raise LookupError(f"service {name!r} is not wired")
        return provider

    async def call(self, target: str, args: dict, *,
                   call: CallContext | None = None) -> CallResult:
        self._need("call")
        return await self._kernel.call(target, args, ctx=self._ctx(call))

    def _ctx(self, call: CallContext | None) -> CallContext:
        if call is not None:
            return replace(call, feature=self._state.name)
        return CallContext(trace=self._kernel.new_trace(), feature=self._state.name)


class KindContext:
    """What a section handler sees while attaching a feature declaration."""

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

    def declare_channel(self, payload: dict[str, Any]) -> Any:
        channel = self._kernel.channels.declare(payload)
        self.publish("channel.declared", payload)
        return channel

    def hook(self, event: str, handler: Handler) -> None:
        dispose = self._kernel.add_hook(self.feature.name, event, handler)
        self.feature.disposers.append(dispose)

    def expose(self, name: str, handler: Handler, *, effect: str,
               timeout: float = 30.0) -> None:
        if not name.startswith(f"{self.feature.name}."):
            raise ValueError(f"{name!r} must start with {self.feature.name + '.'!r}")
        if effect not in EFFECTS:
            raise ValueError(f"effect {effect!r} must be one of {EFFECTS}")
        if not timeout > 0:
            raise ValueError(f"timeout must be positive, got {timeout!r}")
        capability = Capability(
            name=name, owner=self.feature.name, effect=effect,
            timeout=float(timeout), handler=handler,
        )
        self._kernel.add_cap(capability)
        self.feature.disposers.append(lambda: self._kernel.remove_cap(name))
