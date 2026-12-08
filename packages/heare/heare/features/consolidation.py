"""Consolidation feature: periodic fact extraction from recent conversation."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from heare.core.i18n import N_, _
from heare.features import Feature, Features

if TYPE_CHECKING:
    from heare.brain import Brain


def _consolidated_at(root: Path) -> datetime | None:
    try:
        moment = (root / "consolidate.json").stat().st_mtime
        return datetime.fromtimestamp(moment).replace(microsecond=0)
    except (OSError, OverflowError, ValueError):
        return None


def build(brain: Brain, features: Features) -> Feature:
    def read() -> dict[str, object]:
        last = _consolidated_at(Path(brain.settings.memory_dir))
        if last is None:
            note, shown = _("not yet"), "—"
        else:
            stamp = f"{last:%d.%m, %H:%M}"
            note, shown = _("last pass: {when}").format(when=stamp), stamp
        return {
            "state": "ready",
            "note": note,
            "controls": [
                {"kind": "button", "name": "run", "label": N_("Remember now")},
                {
                    "kind": "label",
                    "name": "last",
                    "label": N_("last"),
                    "value": shown,
                },
            ],
        }

    async def write(name: str, value: object) -> None:
        if name != "run":
            raise ValueError(f"unknown action: {name}")
        features.start("consolidation", brain.consolidate_once)

    return Feature(
        id="consolidation",
        title=N_("Remembering"),
        about=N_(
            "Every 5 minutes it reads what was newly said and remembers facts about you."
        ),
        group="memory",
        order=20,
        read=read,
        write=write,
    )
