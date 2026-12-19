"""Telegram messaging channel."""

from __future__ import annotations

import sys
from typing import Any

NAME = "telegram"
ABOUT = "Telegram messaging channel."
NEEDS = ()


async def setup(k: Any) -> dict[str, Any]:
    return {
        "channel": {
            "name": "telegram",
            "forms": ["input", "output"],
            "about": "Telegram messaging channel.",
            "controls": [],
        },
        "process": {
            "command": [sys.executable, "-m", "heare.gateway_cli"],
            "restart": "never",
            "backoff": 1.0,
            "stop_timeout": 5.0,
        },
    }
