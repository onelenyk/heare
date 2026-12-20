"""Telegram messaging channel."""

from __future__ import annotations

import sys
from typing import Any


async def setup(k: Any) -> None:
    k.channel(
        "telegram",
        forms=["input", "output"],
        about="Telegram messaging channel.",
        controls=[],
    )
    k.process(
        [sys.executable, "-m", "heare.gateway_cli"],
        restart="never",
        backoff=1.0,
        stop_timeout=5.0,
    )
