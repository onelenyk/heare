"""Tests for plugin process declarations and the host's process lifecycle."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from heare.features import Features
from heare.plugin_host import PluginHost
from heare.plugins import Kernel
from heare.plugins.adapters import AllowAll, MemoryBackend

FEATURES = (
    Path(__file__).resolve().parents[2]
    / "packages"
    / "heare"
    / "heare"
    / "features"
)

PROCESS = '''
async def setup(k):
    return {"process": {
        "command": ["echo", "hi"],
        "cwd": "/tmp",
        "env": {"A": "1"},
        "restart": "on-failure",
        "backoff": 2.0,
        "stop_timeout": 3.0,
    }}
'''

PROCESS_DEFAULTS = '''
async def setup(k):
    return {"process": {"command": ["echo"]}}
'''


def write_feature(root: Path, name: str, source: str) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    header = f"NAME = {name!r}\nABOUT = 'test feature'\nNEEDS = ()\n\n"
    (folder / "feature.py").write_text(header + source, encoding="utf-8")
    return folder


class StubSupervisor:
    def __init__(self) -> None:
        self.declared: list[dict[str, Any]] = []
        self.started: list[str] = []
        self.stopped: list[str] = []
        self.restarted: list[str] = []
        self.stop_all_calls = 0
        self._status: dict[str, dict[str, Any]] = {}

    def declare(self, spec: dict[str, Any]) -> None:
        self.declared.append(dict(spec))
        self._status[spec["feature"]] = {
            "name": spec["feature"],
            "feature": spec["feature"],
            "command": list(spec["command"]),
            "state": "stopped",
            "pid": None,
            "restarts": 0,
            "error": None,
        }

    async def start(self, name: str) -> bool:
        self.started.append(name)
        return True

    async def stop(self, name: str) -> bool:
        self.stopped.append(name)
        return True

    async def restart(self, name: str) -> bool:
        self.restarted.append(name)
        return True

    def status(self) -> dict[str, dict[str, Any]]:
        return {name: dict(entry) for name, entry in self._status.items()}

    async def stop_all(self) -> None:
        self.stop_all_calls += 1


def make_kernel() -> Kernel:
    return Kernel(backend=MemoryBackend(), approver=AllowAll())


def _features() -> Features:
    return Features(lambda *a, **kw: None)


async def test_process_declaration_collects_registers_and_autostarts(tmp_path):
    write_feature(tmp_path, "worker", PROCESS)
    supervisor = StubSupervisor()
    kernel = make_kernel()
    host = PluginHost(
        kernel, _features(), supervisor=supervisor, autostart_processes=True
    )
    heard: list[dict[str, Any]] = []
    host.add_process_listener(heard.append)
    expected = {
        "feature": "worker",
        "command": ["echo", "hi"],
        "cwd": "/tmp",
        "env": {"A": "1"},
        "restart": "on-failure",
        "backoff": 2.0,
        "stop_timeout": 3.0,
    }
    try:
        await host.boot(features_dir=tmp_path)
        assert host.processes() == [expected]
        assert supervisor.declared == [expected]
        assert heard == [expected]
        assert supervisor.started == ["worker"]
        assert host.process_status() == supervisor.status()
        assert await host.start_process("worker") is True
        assert await host.stop_process("worker") is True
        assert await host.restart_process("worker") is True
        assert supervisor.started == ["worker", "worker"]
        assert supervisor.stopped == ["worker"]
        assert supervisor.restarted == ["worker"]
        await host.aclose()
        assert supervisor.stop_all_calls == 1
    finally:
        host.close()
        await kernel.stop()


async def test_process_defaults_and_autostart_off(tmp_path):
    write_feature(tmp_path, "worker", PROCESS_DEFAULTS)
    supervisor = StubSupervisor()
    kernel = make_kernel()
    host = PluginHost(kernel, _features(), supervisor=supervisor)
    try:
        await host.boot(features_dir=tmp_path)
        expected = {
            "feature": "worker",
            "command": ["echo"],
            "cwd": None,
            "env": {},
            "restart": "never",
            "backoff": 1.0,
            "stop_timeout": 5.0,
        }
        assert host.processes() == [expected]
        assert supervisor.declared == [expected]
        assert supervisor.started == []
        await host.aclose()
        assert supervisor.stop_all_calls == 1
    finally:
        host.close()
        await kernel.stop()


async def test_host_without_supervisor_collects_and_refuses_lifecycle(tmp_path):
    write_feature(tmp_path, "worker", PROCESS_DEFAULTS)
    kernel = make_kernel()
    host = PluginHost(kernel, _features())
    try:
        await host.boot(features_dir=tmp_path)
        assert host.processes() == [{
            "feature": "worker",
            "command": ["echo"],
            "cwd": None,
            "env": {},
            "restart": "never",
            "backoff": 1.0,
            "stop_timeout": 5.0,
        }]
        assert host.process_status() == {}
        with pytest.raises(RuntimeError):
            await host.start_process("worker")
        with pytest.raises(RuntimeError):
            await host.stop_process("worker")
        with pytest.raises(RuntimeError):
            await host.restart_process("worker")
        await host.aclose()
    finally:
        host.close()
        await kernel.stop()


PROCESS_BAD = [
    "return {'process': 'not a dict'}",
    "return {'process': {}}",
    "return {'process': {'command': []}}",
    "return {'process': {'command': 'echo'}}",
    "return {'process': {'command': ['echo', 3]}}",
    "return {'process': {'command': ['']}}",
    "return {'process': {'command': ['echo'], 'cwd': 3}}",
    "return {'process': {'command': ['echo'], 'env': {'A': 3}}}",
    "return {'process': {'command': ['echo'], 'env': 'A=1'}}",
    "return {'process': {'command': ['echo'], 'restart': 'sometimes'}}",
    "return {'process': {'command': ['echo'], 'backoff': 0}}",
    "return {'process': {'command': ['echo'], 'backoff': 'fast'}}",
    "return {'process': {'command': ['echo'], 'stop_timeout': -1}}",
]


@pytest.mark.parametrize("body", PROCESS_BAD)
async def test_invalid_process_fails_at_boot(tmp_path, body):
    write_feature(tmp_path, "worker", f"async def setup(k):\n    {body}\n")
    kernel = make_kernel()
    try:
        with pytest.raises(ValueError):
            await kernel.boot(features_dir=tmp_path)
    finally:
        await kernel.stop()


async def test_voice_and_telegram_declare_their_processes(tmp_path):
    root = tmp_path / "features"
    root.mkdir()
    for name in ("voice", "telegram"):
        shutil.copytree(
            FEATURES / name,
            root / name,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
    supervisor = StubSupervisor()
    kernel = make_kernel()
    host = PluginHost(kernel, _features(), supervisor=supervisor)
    try:
        await host.boot(features_dir=root)
        by_feature = {entry["feature"]: entry for entry in host.processes()}
        assert by_feature["voice"] == {
            "feature": "voice",
            "command": [sys.executable, "-m", "heare.voice"],
            "cwd": None,
            "env": {},
            "restart": "on-failure",
            "backoff": 1.0,
            "stop_timeout": 5.0,
        }
        assert by_feature["telegram"] == {
            "feature": "telegram",
            "command": [sys.executable, "-m", "heare.gateway_cli"],
            "cwd": None,
            "env": {},
            "restart": "never",
            "backoff": 1.0,
            "stop_timeout": 5.0,
        }
    finally:
        host.close()
        await kernel.stop()
