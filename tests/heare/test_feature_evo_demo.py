from __future__ import annotations

import shutil
from pathlib import Path

from heare.features import Features
from heare.kernel import Kernel, Ok
from heare.kernel.adapters import DenyAll, MemoryBackend
from heare.plugin_host import PluginHost


def _plugins_dir(tmp_path: Path) -> Path:
    plugins = (
        Path(__file__).resolve().parents[2]
        / "packages" / "heare" / "heare" / "plugins"
    )
    target = tmp_path / "plugins"
    target.mkdir()
    shutil.copytree(
        plugins / "evo_demo",
        target / "evo_demo",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    return target


async def test_evo_demo_panel_and_tool_share_counter(tmp_path):
    kernel = Kernel(backend=MemoryBackend(), approver=DenyAll())
    host = PluginHost(kernel, Features(lambda *a, **kw: None))
    try:
        await host.boot(plugins_dir=_plugins_dir(tmp_path))
        assert "evo_demo.panel.read" in kernel.capability_names()
        assert "evo_demo.panel.act" in kernel.capability_names()

        read = await kernel.call("evo_demo.panel.read", {})
        assert read == Ok({"state": "ready", "value": 0})

        acted = await kernel.call(
            "evo_demo.panel.act", {"name": "inc", "value": None}
        )
        assert acted == Ok(None)
        read = await kernel.call("evo_demo.panel.read", {})
        assert read == Ok({"state": "ready", "value": 1})

        incremented = await kernel.call("evo_demo.evo_demo_inc", {})
        assert incremented == Ok("counter: 2")
    finally:
        await host.aclose()
        await kernel.stop()
