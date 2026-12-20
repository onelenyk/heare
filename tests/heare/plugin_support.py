"""Helpers for tests that exercise plugins through the real host."""

from __future__ import annotations

import json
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


def write_plugin(
    root: Path,
    name: str,
    source: str,
    *,
    needs: tuple[str, ...] = (),
    about: str = "test feature",
    version: str | None = None,
    manifest: str | None = None,
) -> Path:
    """Write a plugin folder with plugin.toml and plugin.py."""
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    if manifest is None:
        lines = [
            f"id = {json.dumps(name)}",
            f"about = {json.dumps(about)}",
            f"needs = {json.dumps(list(needs))}",
        ]
        if version is not None:
            lines.append(f"version = {json.dumps(version)}")
        manifest = "\n".join(lines) + "\n"
    (folder / "plugin.toml").write_text(manifest, encoding="utf-8")
    (folder / "plugin.py").write_text(source, encoding="utf-8")
    return folder


async def boot_plugin_features(
    box: Any,
    tmp_path: Path,
    names: tuple[str, ...] = ("web",),
    services: dict[str, Any] | None = None,
) -> tuple[Any, Any]:
    from heare.features import Features
    from heare.kernel import Kernel
    from heare.plugin_host import PluginHost

    root = tmp_path / "plugin-features"
    root.mkdir(exist_ok=True)
    for name in names:
        source = (
            Path(__file__).resolve().parents[2]
            / "packages/heare/heare/plugins"
            / name
        )
        target = root / name
        if not target.exists():
            target.symlink_to(source, target_is_directory=True)
    kernel = Kernel(services=dict(services or {}))
    host = PluginHost(kernel, Features(lambda *a, **kw: None), box)
    await host.boot(plugins_dir=root)
    return host, kernel
