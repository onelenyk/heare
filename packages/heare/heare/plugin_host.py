"""Bridge plugin panels into the brain's existing ``Features`` registry.

A plugin feature that declares a ``panel`` publishes it on the kernel bus as
``page.panel``.  ``PluginHost`` subscribes before ``Kernel.boot()``, lets the
bus deliver those catalog messages after boot, and adds one ``Feature`` per
panel to the given registry.

``Feature.read`` is synchronous while plugin capabilities are asynchronous,
so the host runs a panel's local ``panel.read`` capability on a fresh event
loop with ``asyncio.run``.  In the HTTP route ``Features.list`` calls it from a
worker thread through ``asyncio.to_thread``, where no loop is running.  When a
loop is already running in the calling thread (``Features.act`` builds the
returned view through ``_view`` on its own loop), the fresh loop runs in a
short-lived helper thread and this call waits for it: loops cannot be nested.
The limitations this relies on are:

* The read capability is local and must not await loop-bound kernel resources
  (such as the bus mailbox or timers) that belong to the kernel's own loop.
* A read called on a running loop blocks that loop until the local read
  finishes; it must stay a local, quick read.
* The host must be constructed inside the running event loop before
  ``Kernel.boot()`` because subscribing starts the bus mailbox task.

A ``Failed`` kernel result becomes ``ValueError``: ``Features._view`` reports
the read as an error view and the action route reports it as a bad request.
A read that returns a dict passes through unchanged; any other value is
wrapped as ``{"state": "ready", "value": value}``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from heare.features import Feature, Features
from heare.plugins import CallContext, CallResult, Failed, Kernel

_PANEL_TOPIC = "page.panel"
_TOOL_TOPIC = "model.tool"
_CHANNEL_TOPIC = "channel.declared"
_PROCESS_TOPIC = "process.declared"
_GROUP_FALLBACK = "system"
_PANEL_ORDER = 50
# One loop turn is enough for the bus drain task to consume the queued panel
# messages; a few more keep delivery deterministic if the queue grows.
_DRAIN_TURNS = 16
# Used only when Feature.read is called from a running loop: nesting
# asyncio.run is impossible, so the fresh loop gets its own thread.
_READ_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="panel-read")


def _call_in_fresh_loop(kernel: Kernel, target: str) -> CallResult:
    return asyncio.run(kernel.call(target, {}))


def _unwrap(result: CallResult, target: str) -> Any:
    if isinstance(result, Failed):
        detail = f"{target}: {result.kind}"
        if result.message:
            detail = f"{detail}: {result.message}"
        raise ValueError(detail)
    return result.value


class PluginHost:
    """Connects a plugin ``Kernel`` to the existing ``Features`` and ``Toolbox``."""

    def __init__(self, kernel: Kernel, features: Features,
                 toolbox: Any | None = None, supervisor: Any | None = None,
                 autostart_processes: bool = False) -> None:
        self._kernel = kernel
        self._features = features
        self._toolbox = toolbox
        self._supervisor = supervisor
        self._autostart_processes = autostart_processes
        self._panels: list[dict[str, Any]] = []
        self._tools: list[dict[str, Any]] = []
        self._channels: list[dict[str, Any]] = []
        self._channel_listeners: list[Callable[[dict[str, Any]], None]] = []
        self._processes: list[dict[str, Any]] = []
        self._process_listeners: list[Callable[[dict[str, Any]], None]] = []
        self._dispose: list[Callable[[], None]] = [
            kernel.on(_PANEL_TOPIC, self._collect_panel, owner="plugin_host"),
            kernel.on(_TOOL_TOPIC, self._collect_tool, owner="plugin_host"),
            kernel.on(_CHANNEL_TOPIC, self._collect_channel, owner="plugin_host"),
            kernel.on(_PROCESS_TOPIC, self._collect_process, owner="plugin_host"),
        ]

    async def boot(self, *, features_dir: Path) -> None:
        """Boot the kernel, collect its panels and tools, and wire them in."""
        try:
            await self._kernel.boot(features_dir=features_dir)
            for _ in range(_DRAIN_TURNS):
                await asyncio.sleep(0)
            self._register_panels()
            if self._toolbox is not None:
                self._toolbox.set_plugin_tools(self)
            if self._supervisor is not None and self._autostart_processes:
                for entry in self._processes:
                    await self._supervisor.start(entry["feature"])
        except BaseException:
            if self._supervisor is not None:
                await self._supervisor.stop_all()
            self.close()
            raise

    async def notify(self, event: str, **payload: Any) -> int:
        """Tell plugin features about an assembly event they subscribed to."""
        return await self._kernel.fire_hook(event, payload)

    def close(self) -> None:
        """Stop listening for catalog announcements."""
        dispose, self._dispose = self._dispose, []
        for one in dispose:
            one()

    def _collect_panel(self, ctx: CallContext, data: Any) -> None:
        if not isinstance(data, dict):
            raise ValueError(
                f"page.panel payload must be a mapping, got {type(data).__name__}"
            )
        self._panels.append(data)

    def _collect_tool(self, ctx: CallContext, data: Any) -> None:
        if not isinstance(data, dict) or not str(data.get("name") or ""):
            raise ValueError("model.tool payload must be a mapping with a name")
        self._tools.append(data)

    def _collect_channel(self, ctx: CallContext, data: Any) -> None:
        if not isinstance(data, dict):
            raise ValueError(
                f"channel.declared payload must be a mapping, got {type(data).__name__}"
            )
        self._channels.append(data)
        for listener in list(self._channel_listeners):
            listener(data)

    def add_channel_listener(
        self, callback: Callable[[dict[str, Any]], None]
    ) -> None:
        """Call *callback* for each channel declaration collected."""
        self._channel_listeners.append(callback)

    def channel_runtime(self) -> Any | None:
        """The kernel's executable channel service, when it has one."""
        runtime = getattr(self._kernel, "channels", None)
        if runtime is not None:
            return runtime
        return getattr(self._kernel, "services", {}).get("channels")

    def channels(self) -> list[dict[str, Any]]:
        """The channel declarations collected from plugin features."""
        return [dict(entry) for entry in self._channels]

    def _collect_process(self, ctx: CallContext, data: Any) -> None:
        if not isinstance(data, dict):
            raise ValueError(
                f"process.declared payload must be a mapping, got {type(data).__name__}"
            )
        feature = data.get("feature")
        if not isinstance(feature, str) or not feature:
            raise ValueError("process.declared payload must carry a feature name")
        entry = dict(data)
        self._processes.append(entry)
        if self._supervisor is not None:
            self._supervisor.declare(dict(entry))
        for listener in list(self._process_listeners):
            listener(dict(entry))

    def add_process_listener(
        self, callback: Callable[[dict[str, Any]], None]
    ) -> None:
        """Call *callback* for each process declaration collected."""
        self._process_listeners.append(callback)

    def processes(self) -> list[dict[str, Any]]:
        """The process declarations collected from plugin features."""
        return [dict(entry) for entry in self._processes]

    def process_status(self) -> dict[str, Any]:
        """The supervisor's view of every declared process, when there is one."""
        if self._supervisor is None:
            return {}
        return dict(self._supervisor.status())

    def _require_supervisor(self) -> Any:
        if self._supervisor is None:
            raise RuntimeError("no process supervisor is wired")
        return self._supervisor

    async def start_process(self, name: str) -> bool:
        supervisor = self._require_supervisor()
        return bool(await supervisor.start(name))

    async def stop_process(self, name: str) -> bool:
        supervisor = self._require_supervisor()
        return bool(await supervisor.stop(name))

    async def restart_process(self, name: str) -> bool:
        supervisor = self._require_supervisor()
        return bool(await supervisor.restart(name))

    async def aclose(self) -> None:
        """Stop every process the supervisor knows about."""
        if self._supervisor is not None:
            await self._supervisor.stop_all()

    def _register_panels(self) -> None:
        pending = [self._make_feature(panel) for panel in self._panels]
        seen: set[str] = set()
        for feature in pending:
            if feature.id in seen or self._features.has(feature.id):
                raise ValueError(f"a feature named {feature.id!r} already exists")
            seen.add(feature.id)
        for feature in pending:
            self._features.add(feature)

    def _make_feature(self, panel: dict[str, Any]) -> Feature:
        panel_id = str(panel["id"])
        state = self._kernel.features.get(panel_id)
        read_name = str(panel["read"])
        act_name = str(panel["act"])
        ui = panel.get("ui")
        css = panel.get("css")
        return Feature(
            id=panel_id,
            title=str(panel["title"]),
            about=state.about if state is not None else "",
            group=str(panel.get("group") or "") or _GROUP_FALLBACK,
            order=int(panel.get("order", _PANEL_ORDER)),
            read=self._reader(read_name),
            write=self._writer(act_name),
            ui=str(ui) if ui else None,
            css=str(css) if css else None,
        )

    def _reader(self, target: str) -> Callable[[], object]:
        def read() -> object:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                result = _call_in_fresh_loop(self._kernel, target)
            else:
                result = _READ_POOL.submit(
                    _call_in_fresh_loop, self._kernel, target
                ).result()
            value = _unwrap(result, target)
            if isinstance(value, dict):
                return value
            return {"state": "ready", "value": value}

        return read

    def _writer(self, target: str) -> Callable[[str, object], Awaitable[None]]:
        async def write(name: str, value: object) -> None:
            result = await self._kernel.call(
                target, {"name": name, "value": value}
            )
            _unwrap(result, target)

        return write

    # -- the Toolbox provider interface --------------------------------

    @staticmethod
    def _model_name(entry: dict[str, Any]) -> str:
        return str(entry.get("model") or str(entry["name"]).replace(".", "__"))

    def plugin_names(self) -> frozenset[str]:
        return frozenset(self._model_name(entry) for entry in self._tools)

    def plugin_acknowledging(self) -> frozenset[str]:
        return frozenset(
            self._model_name(entry)
            for entry in self._tools
            if entry.get("acknowledging")
        )

    def plugin_allowed(self, toolset: str) -> frozenset[str]:
        def wanted(entry: dict[str, Any]) -> bool:
            sets = entry.get("toolsets") or ()
            if toolset in sets:
                return True
            # The built-in "work" toolset is the union of work and research.
            return toolset == "work" and "research" in sets
        return frozenset(
            self._model_name(entry)
            for entry in self._tools
            if wanted(entry)
        )

    def plugin_tiers(self) -> dict[str, str]:
        tiers: dict[str, str] = {}
        for entry in self._tools:
            tier = str(entry.get("tier") or "").strip().lower()
            if tier == "none":
                tiers[self._model_name(entry)] = "none"
                continue
            if tier not in ("read", "write", "exec"):
                effect = str(entry.get("effect") or "local")
                tier = "exec" if effect == "exec" else (
                    "write" if effect == "change" else "read")
            tiers[self._model_name(entry)] = tier
        return tiers

    def plugin_effects(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for entry in self._tools:
            effect = str(entry.get("effect") or "local")
            out[self._model_name(entry)] = (
                "exec" if effect == "exec" else
                "change" if effect == "change" else "read")
        return out

    def plugin_verbs(
        self,
    ) -> dict[str, tuple[dict[str, Any], Callable[[dict[str, Any]], Awaitable[str]]]]:
        verbs: dict[str, tuple[dict[str, Any], Callable[[dict[str, Any]], Awaitable[str]]]] = {}
        for entry in self._tools:
            capability = str(entry["name"])
            model_name = self._model_name(entry)
            if model_name in verbs:
                raise ValueError(
                    f"plugin tool {model_name!r} is declared twice")
            parameters = entry.get("parameters")
            if not isinstance(parameters, dict):
                parameters = {"type": "object", "properties": {}}
            schema = {
                "type": "function",
                "function": {
                    "name": model_name,
                    "description": str(entry.get("description") or ""),
                    "parameters": parameters,
                },
            }

            async def run(arguments: dict[str, Any],
                          _cap: str = capability) -> str:
                result = await self._kernel.call(
                    _cap, arguments if isinstance(arguments, dict) else {}
                )
                self._features.changed(_cap.split(".", 1)[0])
                if isinstance(result, Failed):
                    return f"Failed: {result.message or result.kind}"
                value = result.value
                if isinstance(value, str):
                    return value
                return json.dumps(value, ensure_ascii=False)

            verbs[model_name] = (schema, run)
        return verbs
