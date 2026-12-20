"""Bridge plugin contributions into the brain's ``Features`` and ``Toolbox``.

A plugin that registers a ``panel`` publishes it on the kernel bus as
``page.panel``.  A plugin skill publishes a model-facing projection as
``model.skill``. ``PluginHost`` subscribes before ``Kernel.boot()``, lets the
bus deliver those catalog messages after boot, and wires them into the given
registry and model adapter.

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
import logging
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from heare.features import Feature, Features
from heare.kernel import CallContext, CallResult, Failed, Kernel

logger = logging.getLogger("heare.plugin_host")

_PANEL_TOPIC = "page.panel"
_SKILL_TOPIC = "model.skill"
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
                 autostart_processes: bool = False,
                 watch: bool = False, watch_interval: float = 0.5) -> None:
        self._kernel = kernel
        self._features = features
        self._toolbox = toolbox
        self._supervisor = supervisor
        self._autostart_processes = autostart_processes
        self._watch = watch
        self._watch_interval = max(0.01, float(watch_interval))
        self._plugins_dir: Path | None = None
        self._plugin_stats: dict[Path, tuple[tuple[str, int, int], ...]] = {}
        self._registered_panels: set[str] = set()
        self._refresh_lock = asyncio.Lock()
        self._watch_task: asyncio.Task[None] | None = None
        self._panels: list[dict[str, Any]] = []
        self._skills: list[dict[str, Any]] = []
        self._channels: list[dict[str, Any]] = []
        self._channel_listeners: list[Callable[[dict[str, Any]], None]] = []
        self._processes: list[dict[str, Any]] = []
        self._process_listeners: list[Callable[[dict[str, Any]], None]] = []
        self._dispose: list[Callable[[], None]] = [
            kernel.on(_PANEL_TOPIC, self._collect_panel, owner="plugin_host"),
            kernel.on(_SKILL_TOPIC, self._collect_skill, owner="plugin_host"),
            kernel.on(_CHANNEL_TOPIC, self._collect_channel, owner="plugin_host"),
            kernel.on(_PROCESS_TOPIC, self._collect_process, owner="plugin_host"),
        ]

    async def boot(self, *, plugins_dir: Path) -> None:
        """Boot the kernel, collect plugin panels and skills, and wire them in."""
        self._plugins_dir = Path(plugins_dir)
        try:
            await self._kernel.boot(plugins_dir=self._plugins_dir)
            for _ in range(_DRAIN_TURNS):
                await asyncio.sleep(0)
            self._register_panels()
            if self._toolbox is not None:
                self._toolbox.set_plugin_tools(self)
            if self._supervisor is not None and self._autostart_processes:
                for entry in self._processes:
                    await self._supervisor.start(entry["feature"])
            self._plugin_stats = self._scan_plugin_stats()
            if self._watch:
                self._watch_task = asyncio.create_task(
                    self._watch_loop(), name="plugin-host-watch"
                )
        except BaseException:
            if self._supervisor is not None:
                await self._supervisor.stop_all()
            self.close()
            raise

    def _scan_plugin_stats(self) -> dict[Path, tuple[tuple[str, int, int], ...]]:
        """Fingerprints of every plugin's manifest, code and local modules."""
        out: dict[Path, tuple[tuple[str, int, int], ...]] = {}
        if self._plugins_dir is None or not self._plugins_dir.is_dir():
            return out
        for entry in sorted(self._plugins_dir.iterdir()):
            if not entry.is_dir() or entry.name == "__pycache__":
                continue
            manifest = entry / "plugin.toml"
            module = entry / "plugin.py"
            if not manifest.is_file() or not module.is_file():
                continue
            files = {manifest, module}
            files.update(
                one for one in entry.rglob("*.py")
                if "__pycache__" not in one.parts
            )
            stats: list[tuple[str, int, int]] = []
            try:
                for path in sorted(files):
                    stat = path.stat()
                    stats.append((str(path.relative_to(entry)), stat.st_mtime_ns, stat.st_size))
            except OSError:
                continue
            out[entry] = tuple(stats)
        return out

    async def refresh(self) -> list[str]:
        """Load new plugin folders, reload changed ones, drop removed ones."""
        async with self._refresh_lock:
            if self._plugins_dir is None:
                return []
            current = self._scan_plugin_stats()
            existing = {
                state.path: state.id
                for state in self._kernel.plugins.values()
            }
            for path, name in list(existing.items()):
                if path not in current:
                    await self._drop_plugin(name)
                    self._plugin_stats.pop(path, None)
            loaded: list[str] = []
            for path, stat in sorted(current.items()):
                if self._plugin_stats.get(path) == stat:
                    continue
                old = existing.get(path)
                if old is not None:
                    await self._drop_plugin(old)
                try:
                    state = await self._kernel.load_plugin(path)
                except Exception:  # noqa: BLE001 — one bad plugin must not stop the rest
                    logger.exception("plugin %s did not load", path.name)
                    self._plugin_stats[path] = stat
                    continue
                self._plugin_stats[path] = stat
                loaded.append(state.id)
            for _ in range(_DRAIN_TURNS):
                await asyncio.sleep(0)
            self._register_panels(announce=bool(loaded))
            if (
                loaded
                and self._supervisor is not None
                and self._autostart_processes
            ):
                for entry in self._processes:
                    if entry.get("feature") in loaded:
                        await self._supervisor.start(entry["feature"])
            return loaded

    async def _watch_loop(self) -> None:
        while True:
            await asyncio.sleep(self._watch_interval)
            try:
                loaded = await self.refresh()
                if loaded:
                    logger.info("plugins loaded: %s", ", ".join(sorted(loaded)))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — watcher must stay alive
                logger.exception("plugin refresh failed")

    def _remove_catalog(self, name: str) -> None:
        self._panels = [
            panel for panel in self._panels
            if str(panel.get("id")) != name
        ]
        self._registered_panels.discard(name)
        self._features.remove(name)
        self._skills = [
            entry for entry in self._skills
            if str(entry.get("name", "")).split(".", 1)[0] != name
        ]
        self._channels = [
            entry for entry in self._channels
            if entry.get("feature") != name
        ]
        self._processes = [
            entry for entry in self._processes
            if entry.get("feature") != name
        ]

    async def _drop_plugin(self, name: str) -> None:
        self._remove_catalog(name)
        self._kernel.unload_plugin(name)
        forget = getattr(self._supervisor, "forget", None)
        if callable(forget):
            await forget(name)

    async def notify(self, event: str, **payload: Any) -> int:
        """Tell plugin features about an assembly event they subscribed to."""
        return await self._kernel.fire_hook(event, payload)

    def close(self) -> None:
        """Stop listening for catalog announcements."""
        task, self._watch_task = self._watch_task, None
        if task is not None and not task.done():
            task.cancel()
        dispose, self._dispose = self._dispose, []
        for one in dispose:
            one()

    def _collect_panel(self, ctx: CallContext, data: Any) -> None:
        if not isinstance(data, dict):
            raise ValueError(
                f"page.panel payload must be a mapping, got {type(data).__name__}"
            )
        self._panels.append(data)

    def _collect_skill(self, ctx: CallContext, data: Any) -> None:
        if not isinstance(data, dict) or not str(data.get("name") or ""):
            raise ValueError("model.skill payload must be a mapping with a name")
        self._skills.append(data)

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
        """The process declarations collected from plugins."""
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
        """Stop the watcher and every process the supervisor knows about."""
        task, self._watch_task = self._watch_task, None
        if task is not None:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self._supervisor is not None:
            await self._supervisor.stop_all()

    def _register_panels(self, *, announce: bool = False) -> None:
        pending: list[Feature] = []
        seen: set[str] = set()
        for panel in self._panels:
            panel_id = str(panel["id"])
            if panel_id in seen:
                raise ValueError(f"a feature named {panel_id!r} already exists")
            seen.add(panel_id)
            if panel_id in self._registered_panels:
                continue
            if self._features.has(panel_id):
                raise ValueError(f"a feature named {panel_id!r} already exists")
            pending.append(self._make_feature(panel))
        for feature in pending:
            self._features.add(feature)
            self._registered_panels.add(feature.id)
            if announce:
                self._features.changed(feature.id)

    def _make_feature(self, panel: dict[str, Any]) -> Feature:
        panel_id = str(panel["id"])
        state = self._kernel.plugins.get(panel_id)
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

    def _reader(self, target: str) -> Callable[[], dict[str, object]]:
        def read() -> dict[str, object]:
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

    def plugin_catalog(self) -> list[dict[str, Any]]:
        """List active plugins with their owned contributions."""
        out: list[dict[str, Any]] = []
        for plugin_id in sorted(self._kernel.plugins):
            state = self._kernel.plugins[plugin_id]
            out.append({
                "id": state.id,
                "about": state.about,
                "version": state.version,
                "needs": list(state.needs),
                "trouble": state.trouble,
                "skills": [
                    str(entry["name"]) for entry in self._skills
                    if str(entry.get("name", "")).split(".", 1)[0] == plugin_id
                ],
                "panels": [
                    str(panel.get("plugin") or panel.get("id"))
                    for panel in self._panels
                    if str(panel.get("plugin") or panel.get("id")) == plugin_id
                ],
                "channels": [
                    str(entry.get("name")) for entry in self._channels
                    if entry.get("feature") == plugin_id
                ],
                "processes": [
                    str(entry.get("feature")) for entry in self._processes
                    if entry.get("feature") == plugin_id
                ],
            })
        return out

    def skill_catalog(self) -> list[dict[str, Any]]:
        """List model-facing skill projections (tool adapters)."""
        return [dict(entry) for entry in self._skills]

    # -- the Toolbox provider interface --------------------------------

    @staticmethod
    def _model_name(entry: dict[str, Any]) -> str:
        return str(entry.get("model") or str(entry["name"]).replace(".", "__"))

    def plugin_names(self) -> frozenset[str]:
        return frozenset(self._model_name(entry) for entry in self._skills)

    def plugin_acknowledging(self) -> frozenset[str]:
        return frozenset(
            self._model_name(entry)
            for entry in self._skills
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
            for entry in self._skills
            if wanted(entry)
        )

    def plugin_tiers(self) -> dict[str, str]:
        tiers: dict[str, str] = {}
        for entry in self._skills:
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
        for entry in self._skills:
            effect = str(entry.get("effect") or "local")
            out[self._model_name(entry)] = (
                "exec" if effect == "exec" else
                "change" if effect == "change" else "read")
        return out

    def plugin_verbs(
        self,
    ) -> dict[str, tuple[dict[str, Any], Callable[[dict[str, Any]], Awaitable[str]]]]:
        verbs: dict[str, tuple[dict[str, Any], Callable[[dict[str, Any]], Awaitable[str]]]] = {}
        for entry in self._skills:
            capability = str(entry["name"])
            model_name = self._model_name(entry)
            if model_name in verbs:
                raise ValueError(
                    f"plugin skill {model_name!r} is declared twice")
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
