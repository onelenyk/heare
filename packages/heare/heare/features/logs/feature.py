"""System logs feature: what the parts reported about their own processes.

A part says a stream broke or a skill was refused over the door's
``/api/input``; the brain keeps the newest lines in ``logs.RECENT`` and
this feature shows them. No conversation words pass here, and nothing
shown here reaches a model.
"""

from __future__ import annotations

from heare import logs
from heare.core.i18n import N_, _

NAME = "logs"
ABOUT = "What the parts reported about their own processes."
NEEDS = ()

# What the page keeps on screen; the book itself keeps more.
_LIMIT = 100
_LEVELS = {
    "debug": N_("debug"),
    "info": N_("info"),
    "warning": N_("warning"),
    "error": N_("error"),
}


def setup(k):
    def read_panel() -> dict[str, object]:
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

    async def act_panel(name: str, value: object) -> dict[str, object]:
        if name == "clear":
            logs.RECENT.clear()
            return {"ok": True}
        raise ValueError(f"unknown action: {name}")

    return {
        "panel": {
            "title": N_("System logs"),
            "group": "system",
            "order": 10,
            "read": read_panel,
            "act": act_panel,
            "effect": "local",
            "ui": "logs/logs.js",
            "css": "logs/logs.css",
        }
    }
