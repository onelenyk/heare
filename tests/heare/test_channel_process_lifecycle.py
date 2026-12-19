"""Channel features run their processes under the active plugin host."""

from __future__ import annotations

import asyncio
import shutil
import sys
from pathlib import Path

from heare.api.registry import Registry
from heare.features import Features
from heare.plugin_host import PluginHost
from heare.plugins import Kernel
from heare.plugins.process import ProcessSupervisor

FEATURES = (
    Path(__file__).resolve().parents[2]
    / "packages"
    / "heare"
    / "heare"
    / "features"
)
VOICE_COMMAND = [sys.executable, "-m", "heare.voice"]
TELEGRAM_COMMAND = [sys.executable, "-m", "heare.gateway_cli"]


def _copy_channels(tmp_path: Path) -> Path:
    root = tmp_path / "plugin-features"
    root.mkdir()
    for name in ("voice", "telegram"):
        shutil.copytree(
            FEATURES / name,
            root / name,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
    return root


async def _settle(turns: int = 80) -> None:
    for _ in range(turns):
        await asyncio.sleep(0)


class FakeProcess:
    def __init__(
        self,
        pid: int,
        command: list[str],
        cwd: str | None,
        env: dict[str, str] | None,
    ) -> None:
        self.pid = pid
        self.command = command
        self.cwd = cwd
        self.env = env
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        self._exited = asyncio.Event()

    def terminate(self) -> None:
        self.terminated = True
        if self.returncode is None:
            self.returncode = -15
        self._exited.set()

    def kill(self) -> None:
        self.killed = True
        if self.returncode is None:
            self.returncode = -9
        self._exited.set()

    async def wait(self) -> int:
        await self._exited.wait()
        assert self.returncode is not None
        return self.returncode


class FakeSpawner:
    def __init__(self) -> None:
        self.processes: list[FakeProcess] = []
        self.commands: list[list[str]] = []
        self._next_pid = 4000

    async def __call__(
        self,
        command: list[str],
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> FakeProcess:
        self._next_pid += 1
        process = FakeProcess(self._next_pid, list(command), cwd, env)
        self.processes.append(process)
        self.commands.append(list(command))
        return process

    def matching(self, command: list[str]) -> list[FakeProcess]:
        return [
            process
            for process, spawned in zip(self.processes, self.commands)
            if spawned == command
        ]


async def test_channel_features_declare_processes_and_channels(tmp_path):
    root = _copy_channels(tmp_path)
    spawner = FakeSpawner()
    supervisor = ProcessSupervisor(spawn=spawner)
    registry = Registry(tmp_path / "parts.json", lambda *a, **kw: None)
    kernel = Kernel()
    host = PluginHost(
        kernel,
        Features(lambda *a, **kw: None),
        supervisor=supervisor,
        autostart_processes=False,
    )
    host.add_channel_listener(registry.declare_channel)
    try:
        await host.boot(features_dir=root)
        await _settle()

        declared = {entry["feature"]: entry for entry in host.processes()}
        assert set(declared) == {"voice", "telegram"}
        assert declared["voice"]["command"] == VOICE_COMMAND
        assert declared["voice"]["restart"] == "on-failure"
        assert declared["voice"]["backoff"] == 1.0
        assert declared["voice"]["stop_timeout"] == 5.0
        assert declared["telegram"]["command"] == TELEGRAM_COMMAND
        assert declared["telegram"]["restart"] == "never"
        assert declared["telegram"]["backoff"] == 1.0
        assert declared["telegram"]["stop_timeout"] == 5.0
        assert spawner.commands == []

        assert [entry["name"] for entry in registry.channels()] == [
            "telegram",
            "voice",
        ]
        assert sorted(entry["name"] for entry in host.channels()) == [
            "telegram",
            "voice",
        ]
    finally:
        await host.aclose()
        host.close()
        await kernel.stop()


async def test_autostarted_processes_stop_restart_and_close(tmp_path):
    root = _copy_channels(tmp_path)
    spawner = FakeSpawner()
    supervisor = ProcessSupervisor(spawn=spawner)
    kernel = Kernel()
    host = PluginHost(
        kernel,
        Features(lambda *a, **kw: None),
        supervisor=supervisor,
        autostart_processes=True,
    )
    try:
        await host.boot(features_dir=root)
        await _settle()

        status = host.process_status()
        assert set(status) == {"voice", "telegram"}
        for name in ("voice", "telegram"):
            entry = status[name]
            assert entry["feature"] == name
            assert entry["state"] == "running"
            assert isinstance(entry["pid"], int)
        assert status["voice"]["pid"] != status["telegram"]["pid"]
        assert sorted(spawner.commands) == sorted([VOICE_COMMAND, TELEGRAM_COMMAND])
        voice = spawner.matching(VOICE_COMMAND)
        telegram = spawner.matching(TELEGRAM_COMMAND)
        assert len(voice) == 1 and len(telegram) == 1
        assert status["voice"]["pid"] == voice[0].pid
        assert status["telegram"]["pid"] == telegram[0].pid

        old_voice_pid = status["voice"]["pid"]
        await host.stop_process("voice")
        await _settle()
        status = host.process_status()
        assert status["voice"]["state"] == "stopped"
        assert voice[0].returncode is not None
        assert status["telegram"]["state"] == "running"
        assert status["telegram"]["pid"] == telegram[0].pid

        # Stopping again is harmless and starts nothing.
        await host.stop_process("voice")
        await _settle()
        assert host.process_status()["voice"]["state"] == "stopped"
        assert spawner.matching(VOICE_COMMAND) == voice

        await host.start_process("voice")
        await _settle()
        status = host.process_status()
        assert status["voice"]["state"] == "running"
        assert status["voice"]["pid"] != old_voice_pid
        voice = spawner.matching(VOICE_COMMAND)
        assert len(voice) == 2
        assert status["voice"]["pid"] == voice[1].pid

        # Starting a running process leaves it alone.
        await host.start_process("voice")
        await _settle()
        assert host.process_status()["voice"]["pid"] == voice[1].pid
        assert spawner.matching(VOICE_COMMAND) == voice

        old_telegram_pid = status["telegram"]["pid"]
        await host.restart_process("telegram")
        await _settle()
        status = host.process_status()
        assert status["telegram"]["state"] == "running"
        assert status["telegram"]["pid"] != old_telegram_pid
        telegram = spawner.matching(TELEGRAM_COMMAND)
        assert len(telegram) == 2
        assert telegram[0].returncode is not None
        assert status["telegram"]["pid"] == telegram[1].pid
        assert status["voice"]["state"] == "running"

        await host.aclose()
        await _settle()
        assert all(process.returncode is not None for process in spawner.processes)
        for entry in host.process_status().values():
            assert entry["state"] in ("stopped", "failed")
    finally:
        if any(process.returncode is None for process in spawner.processes):
            await supervisor.stop_all()
        host.close()
        await kernel.stop()
