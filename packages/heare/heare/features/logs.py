"""System logs feature: what the parts reported about their own processes.

A part says a stream broke or a skill was refused over the door's
``/api/input``; the brain keeps the newest lines in ``logs.RECENT`` and
this feature shows them. No conversation words pass here, and nothing
shown here reaches a model.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from heare import logs
from heare.core.i18n import N_, _
from heare.features import Feature, Features

if TYPE_CHECKING:
    from heare.brain import Brain

# What the page keeps on screen; the book itself keeps more.
_LIMIT = 100
_LEVELS = {
    "debug": N_("debug"),
    "info": N_("info"),
    "warning": N_("warning"),
    "error": N_("error"),
}


def build(brain: Brain, features: Features) -> Feature:
    def read() -> dict[str, object]:
        lines = logs.RECENT.recent(limit=_LIMIT)
        return {
            "state": "ready",
            "note": (_("events: {n}").format(n=len(lines))
                     if lines else _("nothing yet")),
            "empty": _("nothing yet"),
            "labels": {
                "kind": _("kind"),
                "part": _("part"),
                "level": _("level"),
                "when": _("when"),
                "clear": _("Clear"),
            },
            "levels": {name: _(label) for name, label in _LEVELS.items()},
            "logs": [line.view() for line in lines],
        }

    async def write(name: str, value: object) -> None:
        if name == "clear":
            logs.RECENT.clear()
            return
        raise ValueError(f"unknown action: {name}")

    return Feature(
        id="logs",
        title=N_("System logs"),
        about=N_("What the parts reported about their own processes."),
        group="system",
        order=10,
        read=read,
        write=write,
        ui="logs.js",
        css="logs.css",
    )
