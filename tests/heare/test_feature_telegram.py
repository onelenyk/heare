"""Tests for the telegram plugin feature declaring a channel."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any

from heare.features import Features
from heare.plugin_host import PluginHost
from heare.plugins import Kernel
from heare.plugins.adapters import AllowAll, MemoryBackend

TELEGRAM = (
    Path(__file__).resolve().parents[2]
    / "packages"
    / "heare"
    / "heare"
    / "features"
    / "telegram"
)


class FixedClock:
    def now(self) -> float:
        return 1_760_000_000.0

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)


async def _settle(turns: int = 16) -> None:
    for _ in range(turns):
        await asyncio.sleep(0)


async def test_telegram_declares_channel_with_input_and_output(tmp_path):
    root = tmp_path / "features"
    root.mkdir()
    shutil.copytree(
        TELEGRAM,
        root / "telegram",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    kernel = Kernel(
        clock=FixedClock(),
        backend=MemoryBackend(),
        approver=AllowAll(),
    )
    declared: list[dict[str, Any]] = []
    kernel.on(
        "channel.declared",
        lambda ctx, data: declared.append(data)
        if isinstance(data, dict)
        else None,
    )
    host = PluginHost(kernel, Features(lambda *a, **kw: None))
    try:
        await host.boot(features_dir=root)
        await _settle()
        entries: list[dict[str, Any]] = list(declared)
        channels = getattr(host, "channels", None)
        if callable(channels):
            announced = channels()
            if isinstance(announced, dict):
                entries.extend(
                    value for value in announced.values()
                    if isinstance(value, dict)
                )
            else:
                entries.extend(
                    value for value in announced
                    if isinstance(value, dict)
                )
        telegram = [
            entry for entry in entries
            if entry.get("name") == "telegram"
        ]
        assert telegram, "telegram channel was not declared"
        forms = set(telegram[0].get("forms") or ())
        assert {"input", "output"} <= forms
    finally:
        host.close()
        await kernel.stop()
