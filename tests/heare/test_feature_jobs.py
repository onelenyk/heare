"""Jobs feature: panel view and actions through the kernel."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from heare.core.i18n import _
from heare.kernel import Failed, Failure, Kernel, Ok
from heare.kernel.adapters import DenyAll, MemoryBackend


@dataclass
class _Job:
    id: str
    name: str
    schedule: str = "every 1h"
    deliver: str = "chat"
    no_agent: bool = False
    script: str = ""
    has_script: bool = False
    enabled: bool = True
    next_run_at: float | None = None
    last_run_at: float | None = None
    last_status: str = ""
    last_error: str = ""


class _Store:
    def __init__(self) -> None:
        self.jobs: dict[str, _Job] = {}

    def list(self) -> list[_Job]:
        return list(self.jobs.values())

    def pause(self, job_id: str) -> _Job | None:
        job = self.jobs.get(job_id)
        if job is not None:
            job.enabled = False
        return job

    def resume(self, job_id: str) -> _Job | None:
        job = self.jobs.get(job_id)
        if job is not None:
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
        await asyncio.sleep(0)
        job = self.store.jobs.get(job_id)
        if job is not None:
            job.last_status = "ok"
        return job


def _plugins_dir(tmp_path: Path) -> Path:
    plugins = (
        Path(__file__).resolve().parents[2]
        / "packages" / "heare" / "heare" / "plugins"
    )
    target = tmp_path / "plugins"
    target.mkdir()
    (target / "jobs").symlink_to(plugins / "jobs", target_is_directory=True)
    return target


async def _boot(tmp_path: Path, jobs: _Jobs) -> Kernel:
    kernel = Kernel(backend=MemoryBackend(), approver=DenyAll(),
                    services={"jobs": jobs})
    await kernel.boot(plugins_dir=_plugins_dir(tmp_path))
    return kernel


async def settle(turns: int = 40) -> None:
    for _turn in range(turns):
        await asyncio.sleep(0)


async def test_jobs_panel_publishes_metadata_and_capabilities(tmp_path):
    jobs = _Jobs()
    panels: list[dict[str, Any]] = []
    kernel = Kernel(backend=MemoryBackend(), approver=DenyAll(),
                    services={"jobs": jobs})
    kernel.on("page.panel", lambda ctx, data: panels.append(data))
    try:
        await kernel.boot(plugins_dir=_plugins_dir(tmp_path))
        await settle()
        assert panels == [{
            "id": "jobs",
            "plugin": "jobs",
            "title": "Jobs",
            "group": "work",
            "order": 20,
            "ui": "jobs/jobs.js",
            "css": "jobs/jobs.css",
            "read": "jobs.panel.read",
            "act": "jobs.panel.act",
        }]
        assert kernel.capability_names() == [
            "jobs.panel.act", "jobs.panel.read",
        ]
        assert kernel.capability_owners() == {
            "jobs.panel.act": "jobs", "jobs.panel.read": "jobs",
        }
    finally:
        await kernel.stop()


async def test_jobs_panel_read_empty_and_serialized(tmp_path):
    jobs = _Jobs()
    kernel = await _boot(tmp_path, jobs)
    try:
        empty = await kernel.call("jobs.panel.read", {})
        assert empty == Ok({
            "state": "ready",
            "note": _("no jobs yet"),
            "empty": _("no jobs yet"),
            "jobs": [],
        })

        jobs.store.jobs["job-1"] = _Job(
            id="job-1", name="Morning", schedule="every 1d",
            deliver="voice", no_agent=True, script="echo hi",
            enabled=False, next_run_at=2000.0, last_run_at=1000.0,
            last_status="error", last_error="boom",
        )
        jobs.store.jobs["job-2"] = _Job(id="job-2", name="Noon")

        result = await kernel.call("jobs.panel.read", {})
        assert isinstance(result, Ok)
        view = result.value
        assert view["state"] == "ready"
        assert view["note"] == _("jobs: {n}").format(n=2)
        assert view["empty"] == _("no jobs yet")
        assert view["jobs"] == [
            {
                "id": "job-1",
                "name": "Morning",
                "schedule": "every 1d",
                "deliver": "voice",
                "no_agent": True,
                "has_script": True,
                "enabled": False,
                "next_run_at": 2000.0,
                "last_run_at": 1000.0,
                "last_status": "error",
                "last_error": "boom",
            },
            {
                "id": "job-2",
                "name": "Noon",
                "schedule": "every 1h",
                "deliver": "chat",
                "no_agent": False,
                "has_script": False,
                "enabled": True,
                "next_run_at": None,
                "last_run_at": None,
                "last_status": "",
                "last_error": "",
            },
        ]
    finally:
        await kernel.stop()


async def test_jobs_panel_actions_run_pause_resume_remove(tmp_path):
    jobs = _Jobs()
    jobs.store.jobs["job-1"] = _Job(id="job-1", name="Ping")
    kernel = await _boot(tmp_path, jobs)
    try:
        ran = await kernel.call(
            "jobs.panel.act", {"name": "run", "value": "job-1"})
        assert ran == Ok(None)
        assert jobs.ran == ["job-1"]

        paused = await kernel.call(
            "jobs.panel.act", {"name": "pause", "value": " job-1 "})
        assert paused == Ok(None)
        assert jobs.store.jobs["job-1"].enabled is False

        resumed = await kernel.call(
            "jobs.panel.act", {"name": "resume", "value": "job-1"})
        assert resumed == Ok(None)
        assert jobs.store.jobs["job-1"].enabled is True

        removed = await kernel.call(
            "jobs.panel.act", {"name": "remove", "value": "job-1"})
        assert removed == Ok(None)
        assert "job-1" not in jobs.store.jobs

        read = await kernel.call("jobs.panel.read", {})
        assert isinstance(read, Ok)
        assert read.value["jobs"] == []
    finally:
        await kernel.stop()


async def test_jobs_panel_action_rejects_bad_input(tmp_path):
    jobs = _Jobs()
    jobs.store.jobs["job-1"] = _Job(id="job-1", name="Ping")
    kernel = await _boot(tmp_path, jobs)
    try:
        missing = await kernel.call(
            "jobs.panel.act", {"name": "pause", "value": "  "})
        assert isinstance(missing, Failed)
        assert missing.kind == Failure.ERROR
        assert missing.message == "job id is required"

        not_string = await kernel.call(
            "jobs.panel.act", {"name": "pause", "value": 3})
        assert isinstance(not_string, Failed)
        assert not_string.message == "job id is required"

        unknown = await kernel.call(
            "jobs.panel.act", {"name": "explode", "value": "job-1"})
        assert isinstance(unknown, Failed)
        assert unknown.message == "unknown action: explode"
    finally:
        await kernel.stop()
