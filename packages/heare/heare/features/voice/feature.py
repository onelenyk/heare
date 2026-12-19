"""The voice channel: what the person can touch on the microphone and speaker.

The controls are the same defaults the voice body reports, kept here so the
channel can be declared before any voice process is open. Labels use ``N_``
so the existing catalog translates them; this module introduces no new text.
"""

from __future__ import annotations

import sys
from typing import Any

from heare.core.i18n import N_

NAME = "voice"
ABOUT = "The microphone and speaker voice channel."
NEEDS = ()

CONTROLS = [
    {"name": "mic", "kind": "toggle", "label": N_("Microphone"), "value": False},
    {"name": "speaker", "kind": "toggle", "label": N_("Sound"), "value": True},
    {"name": "volume", "kind": "slider", "label": N_("Volume"), "value": 1.0,
     "min": 0, "max": 1, "step": 0.05},
    {"name": "listen", "kind": "choice", "label": N_("Answers"), "value": "judge",
     "options": [{"value": "judge", "label": N_("decides itself")},
                 {"value": "name", "label": N_("only to its name")}]},
    {"name": "keep_heard", "kind": "toggle", "label": N_("Keep recordings"),
     "value": True},
    {"name": "mode", "kind": "label", "label": N_("State"), "value": N_("paused"),
     "head": True},
]


async def setup(k: Any) -> dict[str, Any]:
    return {
        "channel": {
            "name": NAME,
            "forms": ["input", "output"],
            "about": ABOUT,
            "controls": [dict(control) for control in CONTROLS],
        },
        "process": {
            "command": [sys.executable, "-m", "heare.voice"],
            "restart": "on-failure",
            "backoff": 1.0,
            "stop_timeout": 5.0,
        },
    }
