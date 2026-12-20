"""The process lifecycle the API exposes for plugin features."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from aiohttp.test_utils import TestClient, TestServer

from heare.api.server import Screen, build
from heare.config import Settings
from heare.features import Features
from heare.plugin_host import PluginHost
from heare.kernel import Kernel
from heare.kernel.adapters import AllowAll, MemoryBackend
from heare.kernel.process import ProcessSupervisor
from tests.heare.fakes import open_room

PROCESS = '''
async def setup(k):
    k.process(
        ["worker", "--once"],
        cwd="/tmp",
        env={"A": "1"},
        restart="never",
        backoff=0.05,
        stop_timeout=0.5,
    )
'''


def write_feature(root: Path, name: str, source: str) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    manifest = (
        f"id = {json.dumps(name)}\n"
        "about = \"test plugin\"\n"
        "needs = []\n"
    )
    (folder / "plugin.toml").write_text(manifest, encoding="utf-8")
    (folder / "plugin.py").write_text(source, encoding="utf-8")
    return folder


class FakeProcess:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        self._exited = asyncio.Event()

    def terminate(self) -> None:
        self.terminated = True
        self.exit(0)

    def kill(self) -> None:
        self.killed = True
        self.exit(-9)

    def exit(self, code: int) -> None:
        if self.returncode is None:
            self.returncode = code
            self._exited.set()

    async def wait(self) -> int:
        await self._exited.wait()
        assert self.returncode is not None
        return self.returncode


class FakeSpawner:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str | None, dict[str, str] | None]] = []
        self.processes: list[FakeProcess] = []
        self._next_pid = 2000

    async def __call__(
        self,
        command: list[str],
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> FakeProcess:
        self.calls.append(
            (list(command), cwd, dict(env) if env is not None else None)
        )
        self._next_pid += 1
        process = FakeProcess(self._next_pid)
        self.processes.append(process)
        return process


async def _make_host(
    tmp_path: Path, *, with_supervisor: bool = True
) -> tuple[PluginHost, Kernel, FakeSpawner]:
    root = tmp_path / "features"
    write_feature(root, "worker", PROCESS)
    spawner = FakeSpawner()
    supervisor = ProcessSupervisor(spawn=spawner) if with_supervisor else None
    kernel = Kernel(backend=MemoryBackend(), approver=AllowAll())
    host = PluginHost(
        kernel,
        Features(lambda *a, **kw: None),
        supervisor=supervisor,
    )
    await host.boot(plugins_dir=root)
    return host, kernel, spawner


async def _open_api(
    tmp_path: Path, *, plugin_host: Any = None
) -> tuple[Any, TestClient, dict[str, str]]:
    room = await open_room(memory=False)
    room.core.add_output(Screen(room.core))
    settings = Settings(
        path=tmp_path / "config.toml",
        api_token_file=tmp_path / "token",
        screens_dir=tmp_path / "screens",
        parts_file=tmp_path / "parts.json",
        parts_dir=tmp_path / "parts",
        part_tokens_file=tmp_path / "part_tokens.json",
        pair_codes_file=tmp_path / "pair_codes.json",
        memory_dir=tmp_path / "memory",
        heard_dir=tmp_path / "heard",
        machine_name_file=tmp_path / "machine_name",
        backups_dir=tmp_path / "home" / "backups",
    )
    client = TestClient(
        TestServer(build(room.core, settings, plugin_host=plugin_host))
    )
    await client.start_server()
    auth = {"X-Heare-Token": (tmp_path / "token").read_text(encoding="utf-8")}
    return room, client, auth


async def _close(
    room: Any,
    client: TestClient,
    host: PluginHost | None = None,
    kernel: Kernel | None = None,
) -> None:
    await client.close()
    if host is not None:
        await host.aclose()
        host.close()
    if kernel is not None:
        await kernel.stop()
    await room.close()


async def test_processes_are_listed_in_state_and_controlled_by_action(
    tmp_path: Path,
) -> None:
    host, kernel, spawner = await _make_host(tmp_path)
    room, client, auth = await _open_api(tmp_path, plugin_host=host)
    try:
        assert (await client.get("/api/processes")).status == 401
        assert (
            await client.post("/api/processes/worker/start")
        ).status == 401

        listed = await client.get("/api/processes", headers=auth)
        assert listed.status == 200
        body = await listed.json()
        assert body["processes"] == host.processes()
        assert body["status"] == host.process_status()
        assert body["status"]["worker"]["state"] == "stopped"
        state = await (await client.get("/api/state", headers=auth)).json()
        assert state["processes"] == host.process_status()

        started = await client.post(
            "/api/processes/worker/start", headers=auth
        )
        assert started.status == 200
        started_body = await started.json()
        assert started_body["ok"] is True
        assert started_body["name"] == "worker"
        assert started_body["action"] == "start"
        assert started_body["status"]["worker"]["state"] == "running"
        pid = started_body["status"]["worker"]["pid"]
        assert isinstance(pid, int)
        assert spawner.calls == [
            (["worker", "--once"], "/tmp", {"A": "1"})
        ]

        listed = await (await client.get(
            "/api/processes", headers=auth
        )).json()
        assert listed["status"]["worker"]["pid"] == pid
        state = await (await client.get("/api/state", headers=auth)).json()
        assert state["processes"]["worker"]["pid"] == pid

        stopped = await client.post(
            "/api/processes/worker/stop", headers=auth
        )
        assert stopped.status == 200
        stopped_body = await stopped.json()
        assert stopped_body["ok"] is True
        assert stopped_body["action"] == "stop"
        assert stopped_body["status"]["worker"]["state"] == "stopped"
        assert stopped_body["status"]["worker"]["pid"] is None
        assert spawner.processes[0].terminated is True

        restarted = await client.post(
            "/api/processes/worker/restart", headers=auth
        )
        assert restarted.status == 200
        restarted_body = await restarted.json()
        assert restarted_body["ok"] is True
        assert restarted_body["action"] == "restart"
        running = restarted_body["status"]["worker"]
        assert running["state"] == "running"
        assert running["pid"] != pid
        assert len(spawner.processes) == 2
    finally:
        await _close(room, client, host, kernel)


async def test_process_action_refuses_an_unknown_name_or_action(
    tmp_path: Path,
) -> None:
    host, kernel, _spawner = await _make_host(tmp_path)
    room, client, auth = await _open_api(tmp_path, plugin_host=host)
    try:
        unknown = await client.post(
            "/api/processes/nobody/start", headers=auth
        )
        assert unknown.status == 404

        bad_action = await client.post(
            "/api/processes/worker/pause", headers=auth
        )
        assert bad_action.status == 400

        bad_action_unknown = await client.post(
            "/api/processes/nobody/pause", headers=auth
        )
        assert bad_action_unknown.status == 400
    finally:
        await _close(room, client, host, kernel)


async def test_process_routes_report_service_unavailable_without_a_supervisor(
    tmp_path: Path,
) -> None:
    host, kernel, _spawner = await _make_host(tmp_path, with_supervisor=False)
    room, client, auth = await _open_api(tmp_path, plugin_host=host)
    try:
        listed = await client.get("/api/processes", headers=auth)
        assert listed.status == 200
        body = await listed.json()
        assert body["processes"] == host.processes()
        assert body["status"] == {}

        state = await (await client.get("/api/state", headers=auth)).json()
        assert state["processes"] == {}

        refused = await client.post(
            "/api/processes/worker/start", headers=auth
        )
        assert refused.status == 503

        refused_unknown = await client.post(
            "/api/processes/nobody/start", headers=auth
        )
        assert refused_unknown.status == 503
    finally:
        await _close(room, client, host, kernel)


async def test_process_routes_without_a_plugin_host_are_empty_and_unavailable(
    tmp_path: Path,
) -> None:
    room, client, auth = await _open_api(tmp_path)
    try:
        listed = await client.get("/api/processes", headers=auth)
        assert listed.status == 200
        assert await listed.json() == {"processes": [], "status": {}}

        state = await (await client.get("/api/state", headers=auth)).json()
        assert state["processes"] == {}

        refused = await client.post(
            "/api/processes/worker/start", headers=auth
        )
        assert refused.status == 503
    finally:
        await _close(room, client)
