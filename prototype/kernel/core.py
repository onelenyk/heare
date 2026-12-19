"""The kernel: boot order, lifecycle, and the feature loader."""

from __future__ import annotations

import importlib.util
import inspect
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .adapters import DenyAll, Ids
from .api import FeatureApi, FeatureState, KindContext, ROLES
from .attach import attach_declaration
from .bus import Bus
from .expose import Exposed
from .gate import Gate
from .kinds import Kind, load_kinds
from .process import ProcessSession
from .timers import Timers

_NAME = re.compile(r"^[a-z][a-z0-9_]{1,48}$")
# Topics owned by the core's surfaces: a feature may emit them without a subscriber.
RESERVED_PREFIXES = ("heard", "say.", "control.", "model.", "page.", "state.")


@dataclass(frozen=True)
class Manifest:
    name: str
    about: str
    version: int
    mode: str
    needs: tuple[str, ...]
    secrets: tuple[str, ...]
    directory: Path


def scan_manifests(directory: Path) -> list[Manifest]:
    manifests: list[Manifest] = []
    seen: set[str] = set()
    for path in sorted(Path(directory).iterdir()):
        toml_path = path / "feature.toml"
        if not path.is_dir() or not toml_path.exists():
            continue
        raw = tomllib.loads(toml_path.read_text(encoding="utf-8"))
        name = str(raw.get("name") or path.name)
        if not _NAME.fullmatch(name):
            raise ValueError(f"{toml_path}: bad feature name {name!r}")
        if name in seen:
            raise ValueError(f"feature {name!r} is declared twice")
        seen.add(name)
        mode = str(raw.get("mode") or "inline")
        if mode not in ("inline", "process"):
            raise ValueError(f"{toml_path}: mode {mode!r} is not supported yet")
        needs = tuple(str(n) for n in raw.get("needs") or ())
        unknown = set(needs) - ROLES
        if unknown:
            raise ValueError(f"{toml_path}: unknown needs {sorted(unknown)}")
        manifests.append(Manifest(
            name=name, about=str(raw.get("about") or ""),
            version=int(raw.get("version") or 1), mode=mode, needs=needs,
            secrets=tuple(str(s) for s in raw.get("secrets") or ()),
            directory=path,
        ))
    return manifests


def _load_feature_module(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"_feature_{name}", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Kernel:
    def __init__(self, *, clock: Any, backend: Any, approver: Any = None) -> None:
        self.clock = clock
        self.backend = backend
        self.ids = Ids("tr")
        self.gate = Gate(approver if approver is not None else DenyAll())
        self.caps = Exposed(self)
        self.bus = Bus(self)
        self.timers = Timers(self)
        self.kinds: dict[str, Kind] = {}
        self.features: dict[str, FeatureState] = {}
        self._sessions: list[ProcessSession] = []
        self._kinds_dir: Path | None = None
        self._features_dir: Path | None = None

    def new_trace(self) -> str:
        return self.ids.next()

    def mark_trouble(self, feature: str, exc: BaseException) -> None:
        state = self.features.get(feature)
        if state is not None:
            state.trouble = f"{type(exc).__name__}: {exc}"

    async def boot(self, *, kinds_dir: Path, features_dir: Path) -> None:
        self._kinds_dir = Path(kinds_dir)
        self._features_dir = Path(features_dir)
        self.kinds = load_kinds(self._kinds_dir)
        manifests = scan_manifests(self._features_dir)
        try:
            for manifest in manifests:
                state = await self._start(manifest)
                self.features[state.name] = state
            self._check_emits()
        except Exception:
            await self._cleanup()
            raise
        self.timers.rearm()
        self.bus.open()

    async def _cleanup(self) -> None:
        for state in reversed(list(self.features.values())):
            state.dispose()
        self.features.clear()
        for session in self._sessions:
            await session.stop()
        self._sessions.clear()

    async def _start(self, manifest: Manifest) -> FeatureState:
        entry = manifest.directory / "feature.py"
        if not entry.exists():
            raise ValueError(f"{manifest.name}: feature.py is missing")
        state = FeatureState(
            name=manifest.name, about=manifest.about, path=manifest.directory,
            needs=manifest.needs, secrets=manifest.secrets,
        )
        if manifest.mode == "process":
            assert self._kinds_dir is not None and self._features_dir is not None
            session = ProcessSession(self, self._kinds_dir, self._features_dir, state)
            self._sessions.append(session)
            try:
                await session.start()
            except Exception:
                await session.stop()
                self._sessions.remove(session)
                state.dispose()
                raise
            return state
        module = _load_feature_module(entry, manifest.name)
        setup = getattr(module, "setup", None)
        if not callable(setup):
            raise ValueError(f"{manifest.name}: feature.py must define setup(k)")
        api = FeatureApi(self, state)
        try:
            declaration = setup(api)
            if inspect.isawaitable(declaration):
                declaration = await declaration
            attach_declaration(self.kinds, state, lambda: KindContext(self, state), declaration)
        except Exception:
            state.dispose()
            raise
        return state

    def _check_emits(self) -> None:
        known = self.bus.topics()
        for state in self.features.values():
            for topic in state.emits:
                if topic in known or topic.startswith(RESERVED_PREFIXES):
                    continue
                raise ValueError(f"{state.name}: emits {topic!r} but nobody listens")

    async def stop(self) -> None:
        for state in reversed(list(self.features.values())):
            state.dispose()
        self.features.clear()
        for session in self._sessions:
            await session.stop()
        self._sessions.clear()
        await self.timers.stop()
        await self.bus.close()
