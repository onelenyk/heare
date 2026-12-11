"""The brain's small abilities, each with a live state and named actions.

This is an assembly package: it knows memory and the brain's own passes, and
the door knows none of them. The brain hands the registry over the same way
it hands over the mind — the door draws what it is given, never a feature by
name.

Each module under ``heare.features`` registers one ability (or a small
related set) via ``build(brain, features)``. A feature never draws HTML
directly; it either declares ``controls`` in ``read()`` or points ``ui`` /
``css`` at co-located asset files in this package.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import pkgutil
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from heare.core.i18n import N_, _

if TYPE_CHECKING:
    from heare.brain import Brain

logger = logging.getLogger("heare.features")

# The drawers the page shows. A feature names one; a group without features
# is not sent. The number is the drawer's place, not the feature's.
GROUPS: dict[str, tuple[str, int]] = {
    "memory": (N_("Memory"), 10),
    "work": (N_("Work"), 20),
    "system": (N_("System"), 30),
}

_FEATURES_DIR = Path(__file__).resolve().parent
_ASSET_RE = re.compile(r"^[a-z0-9_-]+\.(?:js|css)$")


def _validate_asset(name: str | None, ext: str) -> str | None:
    if name is None:
        return None
    if not _ASSET_RE.fullmatch(name) or not name.endswith(ext):
        raise ValueError(f"invalid feature asset {name!r}; expected [a-z0-9_-]+{ext}")
    return name


def resolve_feature_asset(name: str) -> Path | None:
    """Resolve a co-located feature UI asset (.js or .css) safely."""
    if not _ASSET_RE.fullmatch(name):
        return None
    candidate = (_FEATURES_DIR / name).resolve()
    if not candidate.is_relative_to(_FEATURES_DIR) or not candidate.is_file():
        return None
    return candidate


@dataclass(frozen=True)
class Feature:
    """One ability: what it is, and how to read and change it."""

    id: str
    title: str
    about: str
    group: str
    order: int
    read: Callable[[], dict[str, object]]
    write: Callable[[str, object], Awaitable[None]]
    ui: str | None = None
    css: str | None = None

    def __post_init__(self) -> None:
        _validate_asset(self.ui, ".js")
        _validate_asset(self.css, ".css")


class Features:
    """Every feature the brain has, and the work it may be running."""

    def __init__(self, emit: Callable[..., object]) -> None:
        self._emit = emit
        self._features: dict[str, Feature] = {}
        self._running: dict[str, asyncio.Task[None]] = {}
        # The last failure of each feature, shown until it works again.
        self._errors: dict[str, str] = {}
        # What an action found that is not a failure — «already done».
        self._notes: dict[str, str] = {}

    def add(self, feature: Feature) -> None:
        if feature.id in self._features:
            raise ValueError(f"a feature named {feature.id!r} already exists")
        self._features[feature.id] = feature

    def has(self, id: str) -> bool:
        return id in self._features

    def _view(self, feature: Feature) -> dict[str, object]:
        base: dict[str, object] = {
            "id": feature.id,
            "title": feature.title,
            "about": feature.about,
            "group": feature.group,
            "order": feature.order,
        }
        if feature.ui is not None:
            base["ui"] = f"/features-ui/{feature.ui}"
        if feature.css is not None:
            base["css"] = f"/features-ui/{feature.css}"
        try:
            view = dict(feature.read())
        except Exception:  # noqa: BLE001 — one broken feature must not hide the rest
            logger.exception("feature %s could not be read", feature.id)
            return {
                **base,
                "state": "error",
                "note": _("could not read it"),
                "controls": [],
            }
        if feature.id in self._errors:
            view["note"] = self._errors[feature.id]
        elif feature.id in self._notes:
            view["note"] = self._notes[feature.id]
        task = self._running.get(feature.id)
        if task is not None and not task.done():
            view["state"] = "running"
        return {**base, **view}

    def note(self, id: str, text: str = "") -> None:
        """Show what an action found, or clear it with an empty line."""
        if text:
            self._notes[id] = text
        else:
            self._notes.pop(id, None)

    def list(self) -> dict[str, object]:
        ordered = sorted(
            self._features.values(),
            key=lambda feature: (
                _group_order(feature.group),
                feature.order,
                feature.title,
            ),
        )
        groups: list[dict[str, object]] = []
        seen: set[str] = set()
        for feature in ordered:
            if feature.group in seen:
                continue
            seen.add(feature.group)
            title, order = GROUPS.get(
                feature.group, (feature.group, _group_order(feature.group))
            )
            groups.append({"id": feature.group, "title": title, "order": order})
        return {
            "groups": groups,
            "features": [self._view(feature) for feature in ordered],
        }

    async def act(
        self, id: str, name: object, value: object
    ) -> dict[str, object]:
        """Perform one named action and return the feature as it is after."""
        feature = self._features.get(id)
        if feature is None:
            raise ValueError("unknown feature")
        if not isinstance(name, str) or not name:
            raise ValueError("an action needs a name")
        self._errors.pop(id, None)
        await feature.write(name, value)
        self._emit("feature", id=id, state="changed")
        return {"ok": True, "feature": self._view(feature)}

    def start(
        self, id: str, work_factory: Callable[[], Awaitable[object]]
    ) -> bool:
        """Run work in the background unless this feature is already running.

        A factory, never a coroutine: a start that is refused must not leave
        an un-awaited coroutine behind. The task is kept here so it is not
        collected before it finishes.
        """
        feature = self._features.get(id)
        if feature is None:
            raise ValueError("unknown feature")
        running = self._running.get(id)
        if running is not None and not running.done():
            return False
        task = asyncio.create_task(self._run(id, work_factory))
        self._running[id] = task
        self._emit("feature", id=id, state="running")
        return True

    async def _run(
        self, id: str, work_factory: Callable[[], Awaitable[object]]
    ) -> None:
        state = "done"
        try:
            await work_factory()
        except Exception as exc:  # noqa: BLE001 — a feature fails alone
            logger.exception("feature %s failed", id)
            self._errors[id] = str(exc) or _("error")
            state = "error"
        finally:
            if state == "done":
                self._errors.pop(id, None)
            self._running.pop(id, None)
            self._emit("feature", id=id, state=state)


def _group_order(group: str) -> int:
    return GROUPS.get(group, (group, 0))[1]


def build_features(
    brain: Brain, *, package: str = __name__
) -> Features:
    """Discover and build every feature module under ``heare.features``."""
    features = Features(brain.core.state.emit)
    pkg = importlib.import_module(package)
    pkg_paths = list(getattr(pkg, "__path__", []))
    for mod_info in sorted(
        pkgutil.iter_modules(pkg_paths), key=lambda m: m.name
    ):
        if mod_info.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{package}.{mod_info.name}")
        builder = getattr(mod, "build", None)
        if builder is None:
            continue
        built = builder(brain, features)
        if isinstance(built, Feature):
            features.add(built)
        elif isinstance(built, Iterable):
            for item in built:
                features.add(item)
    return features
