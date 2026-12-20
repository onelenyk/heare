"""What a plugin and its contribution handlers see: a role-gated API and the
single expose door through which anything outside may call their code."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from heare.kernel.adapters import StoreBackend
from heare.kernel.channels import CHANNEL_PREFIXES
from heare.kernel.context import CallContext, CallResult, Handler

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
class PluginState:
    id: str
    about: str
    path: Path
    needs: tuple[str, ...]
    version: str | None = None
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
    """Per-plugin namespaced storage; one backend key per namespace."""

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


class PluginApi:
    """The object handed to ``setup(plugin)``.

    It grants only the roles named in the manifest's ``needs`` and registers
    explicit contributions: skills, panels, channels, processes, hooks.
    A plugin itself is never callable; only its declared skills are.
    """

    def __init__(self, kernel: Any, state: PluginState) -> None:
        self._kernel = kernel
        self._state = state

    @property
    def id(self) -> str:
        return self._state.id

    def _need(self, role: str) -> None:
        if role not in self._state.needs:
            raise PermissionError(f"{self._state.id} did not declare role {role!r}")

    def now(self) -> float:
        self._need("time")
        return self._kernel.clock.now()

    def store(self, namespace: str = "") -> Store:
        self._need("store")
        return Store(self._kernel.backend, f"{self._state.id}/{namespace}")

    async def at(self, due: float, topic: str, data: Any,
                 *, call: CallContext | None = None) -> str:
        self._need("time")
        ctx = self._ctx(call)
        return self._kernel.timers.at(due, topic, data,
                                      owner=self._state.id, trace=ctx.trace)

    def _own(self, topic: str) -> bool:
        return topic.startswith(f"{self._state.id}.")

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
                f"{self._state.id} may only post its own topics, not {topic!r}")
        return await self._kernel.bus.post(topic, data, ctx=self._ctx(call))

    def on(self, topic: str, handler: Handler) -> Callable[[], None]:
        self._need("events")
        if not self._may_listen(topic):
            raise PermissionError(
                f"{self._state.id} may not listen to {topic!r}")
        dispose = self._kernel.bus.on(self._state.id, topic, handler)
        self._state.disposers.append(dispose)
        if topic not in self._state.receives:
            self._state.receives = (*self._state.receives, topic)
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

    def emits(self, *topics: str) -> None:
        """Declare surface topics this plugin may emit."""
        if any(not isinstance(topic, str) or not topic for topic in topics):
            raise ValueError("emits topics must be non-empty strings")
        self._state.emits = tuple(topics)

    # -- explicit contributions ------------------------------------------

    def skill(self, name: str, *, about: str, run: Handler,
              params: dict[str, Any] | None = None,
              effect: str = "local", within: float = 30.0,
              tier: str | None = None, toolsets: tuple[str, ...] | list[str] = (),
              model: str | None = None, acknowledging: bool = False) -> None:
        from heare.kernel.kinds import add_skill
        add_skill(PluginContext(self._kernel, self._state), {
            "name": name,
            "about": about,
            "params": params if params is not None else {"type": "object", "properties": {}},
            "run": run,
            "effect": effect,
            "within": within,
            "tier": tier,
            "toolsets": toolsets,
            "model": model,
            "acknowledging": acknowledging,
        })

    def panel(self, title: str, *, read: Callable[[], Any],
              act: Callable[[str, Any], Any] | None = None,
              group: str = "", order: int = 50,
              effect: str = "change",
              ui: str | None = None, css: str | None = None) -> None:
        from heare.kernel.kinds import add_panel
        add_panel(PluginContext(self._kernel, self._state), {
            "title": title,
            "group": group,
            "order": order,
            "read": read,
            "act": act,
            "effect": effect,
            "ui": ui,
            "css": css,
        })

    def channel(self, name: str, *, forms: tuple[str, ...] | list[str],
                about: str = "", controls: list[dict[str, Any]] | tuple[dict[str, Any], ...] = ()) -> None:
        from heare.kernel.kinds import add_channel
        add_channel(PluginContext(self._kernel, self._state), {
            "name": name,
            "forms": forms,
            "about": about,
            "controls": controls,
        })

    def process(self, command: list[str] | tuple[str, ...], *,
                cwd: str | None = None, env: dict[str, str] | None = None,
                restart: str = "never", backoff: float = 1.0,
                stop_timeout: float = 5.0) -> None:
        from heare.kernel.kinds import add_process
        add_process(PluginContext(self._kernel, self._state), {
            "command": command,
            "cwd": cwd,
            "env": env if env is not None else {},
            "restart": restart,
            "backoff": backoff,
            "stop_timeout": stop_timeout,
        })

    def hook(self, event: str, handler: Handler) -> None:
        from heare.kernel.kinds import add_hook
        add_hook(PluginContext(self._kernel, self._state), (event, handler))

    def _ctx(self, call: CallContext | None) -> CallContext:
        if call is not None:
            return replace(call, feature=self._state.id)
        return CallContext(trace=self._kernel.new_trace(), feature=self._state.id)


class PluginContext:
    """What a contribution handler sees while attaching a plugin."""

    def __init__(self, kernel: Any, state: PluginState) -> None:
        self._kernel = kernel
        self.plugin = state

    def now(self) -> float:
        return self._kernel.clock.now()

    def store(self, namespace: str = "") -> Store:
        return Store(self._kernel.backend, f"{self.plugin.id}/{namespace}")

    def on(self, topic: str, handler: Handler) -> Callable[[], None]:
        dispose = self._kernel.bus.on(self.plugin.id, topic, handler)
        self.plugin.disposers.append(dispose)
        return dispose

    def publish(self, topic: str, data: Any) -> int:
        return self._kernel.bus.publish(topic, data)

    def declare_channel(self, payload: dict[str, Any]) -> Any:
        channel = self._kernel.channels.declare(payload)
        self.publish("channel.declared", payload)
        return channel

    def hook(self, event: str, handler: Handler) -> None:
        dispose = self._kernel.add_hook(self.plugin.id, event, handler)
        self.plugin.disposers.append(dispose)

    def expose(self, name: str, handler: Handler, *, effect: str,
               timeout: float = 30.0) -> None:
        if not name.startswith(f"{self.plugin.id}."):
            raise ValueError(f"{name!r} must start with {self.plugin.id + '.'!r}")
        if effect not in EFFECTS:
            raise ValueError(f"effect {effect!r} must be one of {EFFECTS}")
        if not timeout > 0:
            raise ValueError(f"timeout must be positive, got {timeout!r}")
        capability = Capability(
            name=name, owner=self.plugin.id, effect=effect,
            timeout=float(timeout), handler=handler,
        )
        self._kernel.add_cap(capability)
        self.plugin.disposers.append(lambda: self._kernel.remove_cap(name))
