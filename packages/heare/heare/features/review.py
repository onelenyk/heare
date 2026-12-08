"""Daily review feature: rereads yesterday's conversation once a day."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from heare.core.i18n import N_, _
from heare.features import Feature, Features
from heare.memory.review import last_reviewed

if TYPE_CHECKING:
    from heare.brain import Brain


def _hour(value: object) -> int:
    """A clock hour: an integer 0..23, and a plain numeric string as well."""
    if isinstance(value, bool):
        raise ValueError("hour must be an integer from 0 to 23")
    if isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            raise ValueError("hour must be an integer from 0 to 23")
        value = int(text)
    if not isinstance(value, int) or not 0 <= value <= 23:
        raise ValueError("hour must be an integer from 0 to 23")
    return value


def build(brain: Brain, features: Features) -> Feature:
    def read() -> dict[str, object]:
        enabled = bool(brain.settings.review_enabled)
        last = last_reviewed(Path(brain.settings.memory_dir))
        if not enabled:
            note = _("off")
        elif last is None:
            note = _("not yet")
        else:
            note = _("last: {when}").format(when=f"{last:%d.%m}")
        return {
            "state": "ready" if enabled else "off",
            "note": note,
            "controls": [
                {
                    "kind": "toggle",
                    "name": "enabled",
                    "label": N_("on"),
                    "value": enabled,
                },
                {
                    "kind": "slider",
                    "name": "hour",
                    "label": N_("hour"),
                    "value": int(brain.settings.review_hour),
                    "min": 0,
                    "max": 23,
                    "step": 1,
                    "unit": N_("h"),
                },
                {"kind": "button", "name": "run", "label": N_("Review now")},
                {
                    "kind": "label",
                    "name": "last",
                    "label": N_("last"),
                    "value": f"{last:%d.%m}" if last is not None else "—",
                },
            ],
        }

    async def run() -> None:
        result = await brain.review_once()
        features.note("review")
        if result.already:
            features.note("review", _("Already reviewed today."))
            return
        if result.report is not None and result.report.error:
            raise RuntimeError(result.report.error)

    async def write(name: str, value: object) -> None:
        if name == "enabled":
            if not isinstance(value, bool):
                raise ValueError("enabled must be true or false")
            brain.settings.set("review_enabled", value)
        elif name == "hour":
            brain.settings.set("review_hour", _hour(value))
        elif name == "run":
            features.start("review", run)
        else:
            raise ValueError(f"unknown action: {name}")

    return Feature(
        id="review",
        title=N_("Daily review"),
        about=N_(
            "Once a day it rereads yesterday's conversation and remembers what was missed."
        ),
        group="memory",
        order=10,
        read=read,
        write=write,
    )
