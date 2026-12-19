"""Helpers for tests that exercise plugin features through the real host."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any


class ChatStub:
    """In-memory chat service used by send_message and speak tests."""

    def __init__(self) -> None:
        self.said: list[tuple[str, str]] = []
        self.recorded: list[tuple[str, str]] = []
        self.spoken: list[str] = []

    def emit_said(self, text: str, channel: str = "chat") -> None:
        self.said.append((text, channel))

    async def record_said(self, text: str, channel: str = "chat") -> None:
        self.recorded.append((text, channel))

    async def speak_aloud(self, text: str) -> str:
        self.spoken.append(text)
        return "Spoken aloud."


async def boot_plugin_features(
    box: Any,
    tmp_path: Path,
    names: tuple[str, ...] = ("web",),
    services: dict[str, Any] | None = None,
) -> tuple[Any, Any]:
    from heare.features import Features
    from heare.plugin_host import PluginHost
    from heare.plugins import Kernel

    root = tmp_path / "plugin-features"
    root.mkdir(exist_ok=True)
    for name in names:
        source = (
            Path(__file__).resolve().parents[2]
            / "packages/heare/heare/features"
            / name
        )
        shutil.copytree(source, root / name, dirs_exist_ok=True)
    kernel = Kernel(services=dict(services or {}))
    host = PluginHost(kernel, Features(lambda *a, **kw: None), box)
    await host.boot(features_dir=root)
    return host, kernel
