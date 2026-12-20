"""Cron feature: scheduled jobs managed through the kernel."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from heare.kernel import Failed, Kernel, Ok
from heare.kernel.adapters import DenyAll, MemoryBackend


@dataclass
class _Job:
    id: str
    name: str
    schedule: str
    prompt: str = ""
    script: str = ""
    no_agent: bool = False
    deliver: str = "chat"
    toolset: str = "research"
    enabled: bool = True
    skills: list[str] = field(default_factory=list)
    repeat_left: int | None = None
    last_status: str = ""
    last_error: str = ""


class _Store:
    def __init__(self) -> None:
        self.jobs: dict[str, _Job] = {}
        self._next = 0

    def list(self) -> list[_Job]:
        return list(self.jobs.values())

    def create(self, **kwargs: Any) -> _Job:
        if kwargs.get("schedule") == "bad":
            raise ValueError("bad schedule")
        self._next += 1
        job_id = f"job-{self._next}"
        job = _Job(id=job_id, **kwargs)
        self.jobs[job_id] = job
        return job

    def update(self, job_id: str, **fields: Any) -> _Job | None:
        job = self.jobs.get(job_id)
        if job is None:
            return None
        for key, value in fields.items():
            setattr(job, key, value)
        return job

    def pause(self, job_id: str) -> _Job | None:
        job = self.jobs.get(job_id)
        if job is None:
            return None
        job.enabled = False
        return job

    def resume(self, job_id: str) -> _Job | None:
        job = self.jobs.get(job_id)
        if job is None:
            return None
        job.enabled = True
        return job

    def remove(self, job_id: str) -> bool:
        return self.jobs.pop(job_id, None) is not None


class _Jobs:
    def __init__(self) -> None:
        self.store = _Store()
        self.ran: list[str] = []

    async def run_job(self, job_id: str) -> _Job | None:
        self.ran.append(job_id)
        job = self.store.jobs.get(job_id)
        if job is None:
            return None
        if job.last_status != "error":
            job.last_status = "ok"
        return job


def _plugins_dir(tmp_path: Path) -> Path:
    plugins = (
        Path(__file__).resolve().parents[2]
        / "packages" / "heare" / "heare" / "plugins"
    )
    target = tmp_path / "plugins"
    target.mkdir()
    (target / "cron").symlink_to(plugins / "cron", target_is_directory=True)
    return target


async def _boot(tmp_path: Path, jobs: _Jobs) -> Kernel:
    kernel = Kernel(backend=MemoryBackend(), approver=DenyAll(),
                    services={"jobs": jobs})
    await kernel.boot(plugins_dir=_plugins_dir(tmp_path))
    return kernel


async def test_cron_capability_is_exposed(tmp_path):
    jobs = _Jobs()
    kernel = await _boot(tmp_path, jobs)
    try:
        assert "cron.cron" in kernel.capability_names()
    finally:
        await kernel.stop()


async def test_cron_create_list_pause_remove_through_kernel(tmp_path):
    jobs = _Jobs()
    kernel = await _boot(tmp_path, jobs)
    try:
        empty = await kernel.call("cron.cron", {"action": "list"})
        assert empty == Ok("No scheduled jobs.")

        created = await kernel.call("cron.cron", {
            "action": "create",
            "name": "Morning",
            "schedule": "every 1h",
            "prompt": "Say hello",
        })
        assert created == Ok("Created job job-1 (Morning).")

        listed = await kernel.call("cron.cron", {"action": "list"})
        assert listed == Ok(
            "Scheduled jobs:\n"
            "job-1 [enabled] Morning (every 1h) "
            "[agent(research), deliver=chat]"
        )

        paused = await kernel.call(
            "cron.cron", {"action": "pause", "id": "job-1"})
        assert paused == Ok("Paused job job-1.")
        assert jobs.store.jobs["job-1"].enabled is False

        resumed = await kernel.call(
            "cron.cron", {"action": "resume", "id": "job-1"})
        assert resumed == Ok("Resumed job job-1.")
        assert jobs.store.jobs["job-1"].enabled is True

        removed = await kernel.call(
            "cron.cron", {"action": "remove", "id": "job-1"})
        assert removed == Ok("Removed job job-1.")
        assert "job-1" not in jobs.store.jobs

        missing = await kernel.call(
            "cron.cron", {"action": "remove", "id": "job-1"})
        assert missing == Ok("Job 'job-1' not found.")
    finally:
        await kernel.stop()


async def test_cron_run_uses_jobs_service_and_reports_errors(tmp_path):
    jobs = _Jobs()
    kernel = await _boot(tmp_path, jobs)
    try:
        created = await kernel.call("cron.cron", {
            "action": "create",
            "name": "Ping",
            "schedule": "every 5m",
            "prompt": "Ping",
        })
        assert created == Ok("Created job job-1 (Ping).")

        ran = await kernel.call(
            "cron.cron", {"action": "run", "id": "job-1"})
        assert ran == Ok("Ran job job-1: ok.")
        assert jobs.ran == ["job-1"]

        missing = await kernel.call(
            "cron.cron", {"action": "run", "id": "nope"})
        assert missing == Ok("Job 'nope' not found.")

        jobs.store.jobs["job-1"].last_status = "error"
        jobs.store.jobs["job-1"].last_error = "boom"
        failed = await kernel.call(
            "cron.cron", {"action": "run", "id": "job-1"})
        assert failed == Ok("Ran job job-1: error (boom).")
    finally:
        await kernel.stop()


async def test_cron_rejects_script_and_reports_store_errors(tmp_path):
    jobs = _Jobs()
    kernel = await _boot(tmp_path, jobs)
    try:
        script = await kernel.call("cron.cron", {
            "action": "create",
            "schedule": "every 1m",
            "prompt": "x",
            "script": "rm -rf /",
        })
        assert script == Ok("Shell scripts cannot be set via the cron tool for safety.")

        invalid = await kernel.call("cron.cron", {
            "action": "create",
            "schedule": "bad",
            "prompt": "x",
        })
        assert invalid == Ok("Invalid job: bad schedule")

        missing_id = await kernel.call("cron.cron", {"action": "pause"})
        assert missing_id == Ok("Missing 'id' for cron pause.")

        bad_action = await kernel.call(
            "cron.cron", {"action": "explode", "id": "job-1"}
        )
        assert bad_action == Ok(
            "Invalid action 'explode'. Use list, create, update, pause, "
            "resume, remove, or run."
        )
    finally:
        await kernel.stop()


async def test_cron_without_run_job_support(tmp_path):
    class StoreOnly:
        def __init__(self) -> None:
            self.store = _Store()

    jobs = StoreOnly()
    jobs.store.create(name="A", schedule="every 1m", prompt="p")
    kernel = await _boot(tmp_path, jobs)
    try:
        result = await kernel.call(
            "cron.cron", {"action": "run", "id": "job-1"})
        assert result == Ok("Scheduler does not support running jobs.")
        assert not isinstance(result, Failed)
    finally:
        await kernel.stop()
