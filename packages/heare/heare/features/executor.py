"""Coding executor feature: which engine runs the worker's agent loop."""

from __future__ import annotations

from typing import TYPE_CHECKING

from heare.core.i18n import N_, _
from heare.features import Feature, Features

if TYPE_CHECKING:
    from heare.brain import Brain

_EXECUTORS = ("native", "omp")


def build(brain: Brain, features: Features) -> Feature:
    def read() -> dict[str, object]:
        current = str(getattr(brain.settings, "worker_executor", "native"))
        if current not in _EXECUTORS:
            current = "native"
        return {
            "state": "ready",
            "note": _("native runs here; omp runs in its own process."),
            "controls": [
                {
                    "kind": "choice",
                    "name": "worker_executor",
                    "label": N_("coding executor"),
                    "value": current,
                    "options": [
                        {"value": "native", "label": N_("native")},
                        {"value": "omp", "label": N_("omp")},
                    ],
                },
            ],
        }

    async def write(name: str, value: object) -> None:
        if name != "worker_executor":
            raise ValueError(f"unknown action: {name}")
        executor = str(value or "").strip().lower()
        if executor not in _EXECUTORS:
            raise ValueError(_("the executor is «native» or «omp»"))
        brain.settings.set("worker_executor", executor)

    return Feature(
        id="executor",
        title=N_("Coding executor"),
        about=N_("Which engine runs the coding worker: this process or its own."),
        group="work",
        order=30,
        read=read,
        write=write,
    )
