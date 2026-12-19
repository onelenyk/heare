"""Applying a feature declaration through the registered kinds.

Shared by inline features (in the kernel) and process features (in the
worker), so validation and attachment behave the same on both sides.
"""

from __future__ import annotations

from typing import Any

from .api import FeatureState
from .kinds import Kind


def attach_declaration(kinds: dict[str, Kind], state: FeatureState,
                       make_ctx, declaration: Any) -> None:
    if not isinstance(declaration, dict):
        raise ValueError(f"{state.name}: setup() must return a dict")
    emits = declaration.get("emits") or []
    if not isinstance(emits, (list, tuple)) or not all(isinstance(t, str) for t in emits):
        raise ValueError(f"{state.name}: emits must be a list of topics")
    state.emits = tuple(emits)
    topics: list[str] = []
    for section, value in declaration.items():
        if section == "emits":
            continue
        kind = kinds.get(section)
        if kind is None:
            known = ", ".join(sorted(kinds))
            raise ValueError(f"{state.name}: unknown section {section!r}; kinds: {known}")
        if kind.form == "single":
            items: list[Any] = [value]
        elif kind.form == "map":
            if not isinstance(value, dict):
                raise ValueError(f"{state.name}: section {section!r} must be a mapping")
            items = list(value.items())
        else:
            if not isinstance(value, (list, tuple)):
                raise ValueError(f"{state.name}: section {section!r} must be a list")
            items = list(value)
        for item in items:
            normalized = kind.check(item)
            kind.attach(make_ctx(), normalized)
            if kind.form == "map" and isinstance(normalized, dict):
                topic = normalized.get("topic")
                if isinstance(topic, str):
                    topics.append(topic)
    state.receives = tuple(topics)
