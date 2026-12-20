"""The plugin/skill boundary: plugins are containers, skills are explicit actions."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from heare.features import Features
from heare.kernel import Kernel
from heare.kernel.adapters import MemoryBackend
from heare.plugin_host import PluginHost
from tests.heare.plugin_support import write_plugin


async def _boot(tmp_path: Path) -> tuple[Kernel, PluginHost, Features]:
    kernel = Kernel(backend=MemoryBackend())
    features = Features(lambda *args, **kwargs: None)
    host = PluginHost(kernel, features)
    await host.boot(plugins_dir=tmp_path)
    return kernel, host, features


async def test_plugin_without_skills_does_not_become_a_skill(tmp_path: Path) -> None:
    write_plugin(
        tmp_path,
        "quiet",
        "async def setup(plugin):\n    pass\n",
    )

    kernel, host, _ = await _boot(tmp_path)

    assert list(kernel.plugins) == ["quiet"]
    assert kernel.capability_names() == []
    assert host.skill_catalog() == []
    catalog = host.plugin_catalog()
    assert len(catalog) == 1
    assert catalog[0]["id"] == "quiet"
    assert catalog[0]["skills"] == []


async def test_plugin_registers_explicit_skills(tmp_path: Path) -> None:
    write_plugin(
        tmp_path,
        "demo",
        "async def run(call, args):\n"
        "    return 'ok'\n"
        "\n"
        "async def setup(plugin):\n"
        "    plugin.skill(name='one', about='First.', params={'type': 'object', 'properties': {}}, run=run)\n"
        "    plugin.skill(name='two', about='Second.', params={'type': 'object', 'properties': {}}, run=run, model='legacy_two')\n",
    )

    kernel, host, _ = await _boot(tmp_path)

    skills = {entry["name"]: entry for entry in host.skill_catalog()}
    assert sorted(skills) == ["demo.one", "demo.two"]
    assert skills["demo.one"]["model"] == "mcp__demo__one"
    assert skills["demo.two"]["model"] == "legacy_two"
    assert kernel.capability_owners() == {"demo.one": "demo", "demo.two": "demo"}
    assert "demo" not in kernel.capability_names()
    assert host.plugin_catalog()[0]["skills"] == ["demo.one", "demo.two"]


async def test_removing_plugin_removes_its_skills_and_panel(tmp_path: Path) -> None:
    folder = write_plugin(
        tmp_path,
        "temp",
        "async def run(call, args):\n"
        "    return 'ok'\n"
        "\n"
        "def read():\n"
        "    return {'state': 'ready', 'value': 1}\n"
        "\n"
        "async def setup(plugin):\n"
        "    plugin.skill(name='act', about='Act.', params={'type': 'object', 'properties': {}}, run=run)\n"
        "    plugin.panel(title='Temp', read=read)\n",
    )
    kernel, host, features = await _boot(tmp_path)
    assert features.has("temp")
    assert host.skill_catalog()

    shutil.rmtree(folder)
    loaded = await host.refresh()

    assert loaded == []
    assert "temp" not in kernel.plugins
    assert kernel.capability_names() == []
    assert host.skill_catalog() == []
    assert not features.has("temp")


async def test_setup_must_register_not_return_a_declaration(tmp_path: Path) -> None:
    write_plugin(
        tmp_path,
        "legacy",
        "async def setup(plugin):\n    return {'skills': []}\n",
    )
    kernel = Kernel(backend=MemoryBackend())
    with pytest.raises(ValueError, match="register contributions"):
        await kernel.boot(plugins_dir=tmp_path)
