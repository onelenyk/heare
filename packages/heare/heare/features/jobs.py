"""Jobs feature: scheduled tasks, reminders, and background automations."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING

from heare.core.i18n import N_, _
from heare.features import Feature, Features

if TYPE_CHECKING:
    from heare.brain import Brain


def _field(job: object, key: str, default: object = None) -> object:
    if isinstance(job, dict):
        return job.get(key, default)
    return getattr(job, key, default)


def _serialize(job: object) -> dict[str, object]:
    return {
        "id": str(_field(job, "id", "") or ""),
        "name": str(_field(job, "name", "") or ""),
        "schedule": str(_field(job, "schedule", "") or ""),
        "deliver": _field(job, "deliver", "") or "",
        "no_agent": bool(_field(job, "no_agent", False)),
        "has_script": bool(_field(job, "script", "") or _field(job, "has_script", False)),
        "enabled": bool(_field(job, "enabled", True)),
        "next_run_at": _field(job, "next_run_at"),
        "last_run_at": _field(job, "last_run_at"),
        "last_status": _field(job, "last_status"),
        "last_error": _field(job, "last_error"),
    }


def _list_jobs(jobs: object) -> list[object]:
    if jobs is None:
        return []
    store = getattr(jobs, "store", None)
    if store is not None and callable(getattr(store, "list", None)):
        return list(store.list())
    if callable(getattr(jobs, "list", None)):
        return list(jobs.list())
    return []


def build(brain: Brain, features: Features) -> Feature:
    def read() -> dict[str, object]:
        jobs = getattr(brain, "jobs", None)
        items = _list_jobs(jobs)
        return {
            "state": "ready",
            "note": _("jobs: {n}").format(n=len(items)) if items else _("no jobs yet"),
            "empty": _("no jobs yet"),
            "jobs": [_serialize(job) for job in items],
        }

    async def write(name: str, value: object) -> None:
        jobs = getattr(brain, "jobs", None)
        if jobs is None:
            raise RuntimeError("jobs are not available")
        if not isinstance(value, str) or not value.strip():
            raise ValueError("job id is required")
        job_id = value.strip()

        if name == "run":
            async def _run() -> None:
                res = jobs.run_job(job_id)
                if inspect.isawaitable(res):
                    await res

            features.start("jobs", _run)
            return

        store = getattr(jobs, "store", None)
        if store is None:
            raise RuntimeError("job store is not available")
        if name in ("pause", "resume", "remove"):
            action = getattr(store, name)
            res = action(job_id)
            if inspect.isawaitable(res):
                await res
            return

        raise ValueError(f"unknown action: {name}")

    return Feature(
        id="jobs",
        title=N_("Jobs"),
        about=N_("Scheduled tasks, reminders, and background automations."),
        group="work",
        order=20,
        read=read,
        write=write,
        ui="jobs.js",
        css="jobs.css",
    )
