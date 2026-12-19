"""Tests for ProcessSupervisor lifecycle with deterministic fake processes."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from heare.plugins.process import ProcessSupervisor


class FakeProcess:
    def __init__(self, pid: int, *, ignore_terminate: bool = False) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        self._ignore_terminate = ignore_terminate
        self._exited = asyncio.Event()

    def terminate(self) -> None:
        self.terminated = True
        if not self._ignore_terminate:
            self.exit(0)

    def kill(self) -> None:
        self.killed = True
        self.exit(-9)

    def exit(self, returncode: int) -> None:
        if self.returncode is None:
            self.returncode = returncode
            self._exited.set()

    async def wait(self) -> int:
        await self._exited.wait()
        assert self.returncode is not None
        return self.returncode


class FakeSpawner:
    def __init__(
        self,
        *,
        ignore_terminate: bool = False,
        fail_times: int = 0,
    ) -> None:
        self.calls: list[tuple[list[str], str | None, dict[str, str] | None]] = []
        self.handles: list[FakeProcess] = []
        self.times: list[float] = []
        self.ignore_terminate = ignore_terminate
        self.fail_times = fail_times
        self._pid = 1000

    async def spawn(
        self,
        command: list[str],
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> FakeProcess:
        self.calls.append(
            (list(command), cwd, dict(env) if env is not None else None)
        )
        self.times.append(asyncio.get_running_loop().time())
        if self.fail_times:
            self.fail_times -= 1
            raise RuntimeError("spawn failed")
        handle = FakeProcess(
            self._pid, ignore_terminate=self.ignore_terminate
        )
        self._pid += 1
        self.handles.append(handle)
        return handle


async def eventually(predicate: Any, *, timeout: float = 1.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.001)


STATUS_KEYS = {
    "name",
    "feature",
    "command",
    "state",
    "pid",
    "restarts",
    "error",
}


async def test_start_stop_idempotent_and_status_fields() -> None:
    spawner = FakeSpawner()
    changes: list[dict[str, Any]] = []
    supervisor = ProcessSupervisor(
        spawn=spawner.spawn, on_change=changes.append
    )
    supervisor.declare(
        {
            "feature": "voice",
            "command": ["python", "-m", "voice"],
            "cwd": "/tmp",
            "env": {"X": "1"},
            "restart": "never",
            "backoff": 0.01,
            "stop_timeout": 0.05,
        }
    )

    initial = supervisor.status()
    assert set(initial) == {"voice"}
    assert initial["voice"] == {
        "name": "voice",
        "feature": "voice",
        "command": ["python", "-m", "voice"],
        "state": "stopped",
        "pid": None,
        "restarts": 0,
        "error": None,
    }
    assert spawner.calls == []
    assert changes == []

    assert await supervisor.start("voice") is True
    handle = spawner.handles[0]
    assert spawner.calls[0] == (
        ["python", "-m", "voice"],
        "/tmp",
        {"X": "1"},
    )
    running = supervisor.status()["voice"]
    assert running["state"] == "running"
    assert running["pid"] == handle.pid
    assert running["error"] is None

    assert await supervisor.start("voice") is False
    assert len(spawner.handles) == 1

    running["command"].append("mutated")
    assert supervisor.status()["voice"]["command"] == [
        "python",
        "-m",
        "voice",
    ]

    assert await supervisor.stop("voice") is True
    assert handle.terminated is True
    assert handle.killed is False
    stopped = supervisor.status()["voice"]
    assert stopped["state"] == "stopped"
    assert stopped["pid"] is None
    assert stopped["error"] is None

    assert await supervisor.stop("voice") is False
    assert [change["state"] for change in changes] == [
        "starting",
        "running",
        "stopped",
    ]
    assert all(set(change) == STATUS_KEYS for change in changes)


async def test_unknown_process_raises_key_error() -> None:
    supervisor = ProcessSupervisor(spawn=FakeSpawner().spawn)
    for call in (supervisor.start, supervisor.stop, supervisor.restart):
        with pytest.raises(KeyError):
            await call("missing")


async def test_restart_replaces_running_and_starts_stopped() -> None:
    spawner = FakeSpawner()
    supervisor = ProcessSupervisor(spawn=spawner.spawn)
    supervisor.declare({"feature": "p", "command": ["p"]})

    assert await supervisor.start("p") is True
    first = spawner.handles[0]
    assert await supervisor.restart("p") is True
    assert first.terminated is True
    assert len(spawner.handles) == 2
    second = spawner.handles[1]
    assert supervisor.status()["p"]["state"] == "running"
    assert supervisor.status()["p"]["pid"] == second.pid

    assert await supervisor.stop("p") is True
    assert supervisor.status()["p"]["state"] == "stopped"
    assert await supervisor.restart("p") is True
    assert len(spawner.handles) == 3
    assert supervisor.status()["p"]["state"] == "running"
    await supervisor.stop_all()


async def test_stop_terminates_then_kills_after_timeout() -> None:
    spawner = FakeSpawner(ignore_terminate=True)
    supervisor = ProcessSupervisor(spawn=spawner.spawn)
    supervisor.declare(
        {
            "feature": "stubborn",
            "command": ["stubborn"],
            "stop_timeout": 0.02,
        }
    )

    assert await supervisor.start("stubborn") is True
    handle = spawner.handles[0]
    assert await supervisor.stop("stubborn") is True
    assert handle.terminated is True
    assert handle.killed is True
    assert handle.returncode == -9
    entry = supervisor.status()["stubborn"]
    assert entry["state"] == "stopped"
    assert entry["pid"] is None


async def test_restart_never_does_not_restart() -> None:
    spawner = FakeSpawner()
    supervisor = ProcessSupervisor(spawn=spawner.spawn)
    supervisor.declare(
        {"feature": "crash", "command": ["crash"], "restart": "never"}
    )
    supervisor.declare(
        {"feature": "clean", "command": ["clean"], "restart": "never"}
    )

    assert await supervisor.start("crash") is True
    spawner.handles[0].exit(2)
    await eventually(
        lambda: supervisor.status()["crash"]["state"] == "failed"
    )
    entry = supervisor.status()["crash"]
    assert entry["restarts"] == 0
    assert entry["error"] is not None
    assert entry["pid"] is None
    await asyncio.sleep(0.02)
    assert len(spawner.handles) == 1

    assert await supervisor.start("clean") is True
    spawner.handles[1].exit(0)
    await eventually(
        lambda: supervisor.status()["clean"]["state"] == "stopped"
    )
    entry = supervisor.status()["clean"]
    assert entry["restarts"] == 0
    assert entry["error"] is None
    await asyncio.sleep(0.02)
    assert len(spawner.handles) == 2

    assert await supervisor.stop("crash") is False


async def test_restart_on_failure_only_restarts_nonzero_exits() -> None:
    spawner = FakeSpawner()
    supervisor = ProcessSupervisor(spawn=spawner.spawn)
    supervisor.declare(
        {
            "feature": "clean",
            "command": ["clean"],
            "restart": "on-failure",
            "backoff": 0.01,
        }
    )
    supervisor.declare(
        {
            "feature": "crash",
            "command": ["crash"],
            "restart": "on-failure",
            "backoff": 0.01,
        }
    )

    assert await supervisor.start("clean") is True
    spawner.handles[0].exit(0)
    await eventually(
        lambda: supervisor.status()["clean"]["state"] == "stopped"
    )
    await asyncio.sleep(0.03)
    assert len(spawner.handles) == 1
    assert supervisor.status()["clean"]["restarts"] == 0

    assert await supervisor.start("crash") is True
    spawner.handles[1].exit(3)
    await eventually(
        lambda: len(spawner.handles) == 3
        and supervisor.status()["crash"]["state"] == "running"
    )
    crash = supervisor.status()["crash"]
    assert crash["restarts"] == 1
    assert crash["pid"] == spawner.handles[2].pid
    assert crash["error"] is None

    spawner.handles[2].exit(-15)
    await eventually(
        lambda: len(spawner.handles) == 4
        and supervisor.status()["crash"]["state"] == "running"
    )
    assert supervisor.status()["crash"]["restarts"] == 2
    await supervisor.stop_all()


async def test_restart_always_restarts_and_honors_backoff() -> None:
    spawner = FakeSpawner()
    changes: list[dict[str, Any]] = []
    restarting_times: list[float] = []
    spawn_counts_at_restart: list[int] = []

    def on_change(change: dict[str, Any]) -> None:
        changes.append(change)
        if change["state"] == "restarting":
            restarting_times.append(asyncio.get_running_loop().time())
            spawn_counts_at_restart.append(len(spawner.handles))

    supervisor = ProcessSupervisor(
        spawn=spawner.spawn, on_change=on_change
    )
    supervisor.declare(
        {
            "feature": "loop",
            "command": ["loop"],
            "restart": "always",
            "backoff": 0.05,
        }
    )

    assert await supervisor.start("loop") is True
    spawner.handles[0].exit(0)
    await eventually(
        lambda: len(spawner.handles) == 2
        and supervisor.status()["loop"]["state"] == "running"
    )
    assert spawn_counts_at_restart == [1]
    assert spawner.times[1] - restarting_times[0] >= 0.04
    assert supervisor.status()["loop"]["restarts"] == 1
    assert supervisor.status()["loop"]["pid"] == spawner.handles[1].pid

    spawner.handles[1].exit(1)
    await eventually(
        lambda: supervisor.status()["loop"]["restarts"] == 2
        and len(spawner.handles) == 3
        and supervisor.status()["loop"]["state"] == "running"
    )
    await supervisor.stop("loop")
    assert supervisor.status()["loop"]["state"] == "stopped"
    assert any(change["state"] == "starting" for change in changes[2:])


async def test_spawn_failure_marks_failed_without_restart() -> None:
    spawner = FakeSpawner(fail_times=1)
    supervisor = ProcessSupervisor(spawn=spawner.spawn)
    supervisor.declare(
        {"feature": "bad", "command": ["bad"], "restart": "never"}
    )

    assert await supervisor.start("bad") is False
    entry = supervisor.status()["bad"]
    assert entry["state"] == "failed"
    assert entry["pid"] is None
    assert entry["restarts"] == 0
    assert entry["error"] == "spawn failed"
    assert len(spawner.calls) == 1
    await asyncio.sleep(0.02)
    assert len(spawner.calls) == 1


async def test_spawn_failure_retries_per_policy() -> None:
    spawner = FakeSpawner(fail_times=1)
    supervisor = ProcessSupervisor(spawn=spawner.spawn)
    supervisor.declare(
        {
            "feature": "flaky",
            "command": ["flaky"],
            "restart": "on-failure",
            "backoff": 0.01,
        }
    )

    assert await supervisor.start("flaky") is False
    assert supervisor.status()["flaky"]["state"] in (
        "failed",
        "restarting",
    )
    await eventually(
        lambda: len(spawner.handles) == 1
        and supervisor.status()["flaky"]["state"] == "running"
    )
    entry = supervisor.status()["flaky"]
    assert entry["restarts"] == 1
    assert entry["error"] is None
    assert entry["pid"] == spawner.handles[0].pid
    assert len(spawner.calls) == 2
    await supervisor.stop_all()


async def test_stop_suppresses_pending_restart() -> None:
    spawner = FakeSpawner()
    stop_task: list[asyncio.Task[bool]] = []
    stop_result: list[bool] = []
    supervisor: ProcessSupervisor

    async def stop_on_restart() -> bool:
        result = await supervisor.stop("again")
        stop_result.append(result)
        return result

    def on_change(change: dict[str, Any]) -> None:
        if change["state"] == "restarting" and not stop_task:
            stop_task.append(asyncio.create_task(stop_on_restart()))

    supervisor = ProcessSupervisor(
        spawn=spawner.spawn, on_change=on_change
    )
    supervisor.declare(
        {
            "feature": "again",
            "command": ["again"],
            "restart": "always",
            "backoff": 0.05,
        }
    )

    assert await supervisor.start("again") is True
    spawner.handles[0].exit(1)
    await eventually(lambda: bool(stop_task))
    assert await stop_task[0] is True
    assert stop_result == [True]
    assert supervisor.status()["again"]["state"] == "stopped"
    await asyncio.sleep(0.08)
    assert len(spawner.handles) == 1
    assert supervisor.status()["again"]["state"] == "stopped"
    assert await supervisor.stop("again") is False


async def test_stop_all_stops_running_and_pending_restart() -> None:
    spawner = FakeSpawner()
    stop_task: list[asyncio.Task[None]] = []
    supervisor: ProcessSupervisor

    def on_change(change: dict[str, Any]) -> None:
        if (
            change["name"] == "restarting"
            and change["state"] == "restarting"
            and not stop_task
        ):
            stop_task.append(asyncio.create_task(supervisor.stop_all()))

    supervisor = ProcessSupervisor(
        spawn=spawner.spawn, on_change=on_change
    )
    supervisor.declare(
        {"feature": "running", "command": ["a"], "restart": "never"}
    )
    supervisor.declare(
        {
            "feature": "restarting",
            "command": ["b"],
            "restart": "always",
            "backoff": 0.05,
        }
    )

    assert await supervisor.start("running") is True
    assert await supervisor.start("restarting") is True
    running_handle = spawner.handles[0]
    restarting_handle = spawner.handles[1]
    restarting_handle.exit(1)
    await eventually(lambda: bool(stop_task))
    await stop_task[0]

    status = supervisor.status()
    assert status["running"]["state"] == "stopped"
    assert status["restarting"]["state"] == "stopped"
    assert running_handle.terminated is True
    assert running_handle.killed is False

    await asyncio.sleep(0.08)
    assert len(spawner.handles) == 2
    await supervisor.stop_all()


async def test_declare_validates_spec_and_accepts_name_alias() -> None:
    supervisor = ProcessSupervisor(spawn=FakeSpawner().spawn)
    supervisor.declare({"name": "voice", "command": ["voice"]})
    entry = supervisor.status()["voice"]
    assert entry["name"] == "voice"
    assert entry["feature"] == "voice"
    assert entry["state"] == "stopped"

    bad_specs: list[dict[str, Any]] = [
        {},
        {"feature": "", "command": ["x"]},
        {"feature": "x", "command": []},
        {"feature": "x", "command": "x"},
        {"feature": "x", "command": [""]},
        {"feature": "x", "command": ["a", 2]},
        {"feature": "x", "command": ["a"], "cwd": 5},
        {"feature": "x", "command": ["a"], "env": {"A": 1}},
        {"feature": "x", "command": ["a"], "env": []},
        {"feature": "x", "command": ["a"], "restart": "sometimes"},
        {"feature": "x", "command": ["a"], "backoff": 0},
        {"feature": "x", "command": ["a"], "backoff": -1},
        {"feature": "x", "command": ["a"], "backoff": True},
        {"feature": "x", "command": ["a"], "stop_timeout": 0},
        {"feature": "x", "name": "y", "command": ["a"]},
    ]
    for spec in bad_specs:
        with pytest.raises(ValueError):
            supervisor.declare(spec)


async def test_declare_refuses_active_process() -> None:
    spawner = FakeSpawner()
    supervisor = ProcessSupervisor(spawn=spawner.spawn)
    supervisor.declare({"feature": "busy", "command": ["busy"]})
    assert await supervisor.start("busy") is True
    with pytest.raises(RuntimeError):
        supervisor.declare({"feature": "busy", "command": ["other"]})
    await supervisor.stop_all()
    supervisor.declare({"feature": "busy", "command": ["other"]})
    assert supervisor.status()["busy"]["command"] == ["other"]
