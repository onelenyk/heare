"""Cron tool: manage and run recurring or scheduled jobs."""

from __future__ import annotations

from typing import Any

NAME = "cron"
ABOUT = "Scheduled jobs."
NEEDS = ("jobs",)


def _store_of(jobs: Any) -> Any:
    return getattr(jobs, "store", jobs)


def _format_job(job: Any) -> str:
    state = "enabled" if job.enabled else "paused"
    mode = "no_agent" if job.no_agent else f"agent({job.toolset})"
    status = f" last={job.last_status}" if job.last_status else ""
    return f"{job.id} [{state}] {job.name} ({job.schedule}) [{mode}, deliver={job.deliver}{status}]"


def _make_runner(jobs: Any) -> Any:
    store = _store_of(jobs)

    async def run_cron(call: Any, arguments: dict[str, Any]) -> str:
        action = str(arguments.get("action") or "list").strip().lower()

        if action == "list":
            items = store.list()
            if not items:
                return "No scheduled jobs."
            return "Scheduled jobs:\n" + "\n".join(_format_job(j) for j in items)

        if action == "create":
            schedule = str(arguments.get("schedule") or "").strip()
            prompt = str(arguments.get("prompt") or "").strip()
            script = str(arguments.get("script") or "").strip()
            if script:
                return "Shell scripts cannot be set via the cron tool for safety."
            if not schedule:
                return "Missing 'schedule' for cron create."
            if not prompt:
                return "Missing 'prompt' for cron create."
            name = str(arguments.get("name") or "").strip()
            kwargs: dict[str, Any] = {
                "name": name,
                "schedule": schedule,
                "prompt": prompt,
                "script": "",
                "no_agent": bool(arguments.get("no_agent", False)),
                "deliver": str(arguments.get("deliver") or "chat").strip().lower(),
                "toolset": str(arguments.get("toolset") or "research").strip() or "research",
            }
            if "skills" in arguments and arguments["skills"] is not None:
                kwargs["skills"] = [str(s) for s in arguments["skills"]]
            if arguments.get("repeat_left") is not None:
                kwargs["repeat_left"] = int(arguments["repeat_left"])
            try:
                created = store.create(**kwargs)
            except ValueError as exc:
                return f"Invalid job: {exc}"
            return f"Created job {created.id} ({created.name})."

        job_id = str(arguments.get("id") or "").strip()
        if not job_id:
            return f"Missing 'id' for cron {action}."

        if action == "update":
            if "script" in arguments and str(arguments["script"] or "").strip():
                return "Shell scripts cannot be set via the cron tool for safety."
            fields: dict[str, Any] = {}
            for key in (
                "name",
                "schedule",
                "prompt",
                "skills",
                "no_agent",
                "deliver",
                "toolset",
                "repeat_left",
                "enabled",
            ):
                if key in arguments and arguments[key] is not None:
                    fields[key] = arguments[key]
            if not fields:
                return "No fields provided for cron update."
            try:
                updated = store.update(job_id, **fields)
            except ValueError as exc:
                return f"Invalid update: {exc}"
            return f"Updated job {job_id}." if updated is not None else f"Job '{job_id}' not found."

        if action == "pause":
            paused = store.pause(job_id)
            return f"Paused job {job_id}." if paused is not None else f"Job '{job_id}' not found."

        if action == "resume":
            try:
                resumed = store.resume(job_id)
            except ValueError as exc:
                return f"Invalid resume: {exc}"
            return f"Resumed job {job_id}." if resumed is not None else f"Job '{job_id}' not found."

        if action == "remove":
            removed = store.remove(job_id)
            return f"Removed job {job_id}." if removed else f"Job '{job_id}' not found."

        if action == "run":
            if not hasattr(jobs, "run_job"):
                return "Scheduler does not support running jobs."
            ran = await jobs.run_job(job_id)
            if ran is None:
                return f"Job '{job_id}' not found."
            if ran.last_error:
                return f"Ran job {job_id}: {ran.last_status} ({ran.last_error})."
            return f"Ran job {job_id}: {ran.last_status}."

        return f"Invalid action '{action}'. Use list, create, update, pause, resume, remove, or run."

    return run_cron


async def setup(k: Any) -> dict[str, Any]:
    jobs = k.service("jobs")
    return {
        "tools": [
            {
                "name": "cron",
                "model": "cron",
                "about": (
                    "Create, list, update, pause, resume, remove, or run scheduled jobs. "
                    "Supports 'at <ISO or HH:MM>', 'every <Ns|Nm|Nh|Nd>', or 5-field cron schedules."
                ),
                "params": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": [
                                "list", "create", "update", "pause", "resume", "remove", "run",
                            ],
                            "description": "Operation to perform.",
                        },
                        "id": {
                            "type": "string",
                            "description": "Job id for update/pause/resume/remove/run.",
                        },
                        "name": {"type": "string", "description": "Human-readable job name."},
                        "schedule": {
                            "type": "string",
                            "description": "Schedule: 'at <ISO or HH:MM>', 'every <Ns|Nm|Nh|Nd>', or 5-field cron.",
                        },
                        "prompt": {
                            "type": "string",
                            "description": "Prompt or direct message text.",
                        },
                        "skills": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Skill names whose SKILL.md bodies are injected into the prompt.",
                        },
                        "no_agent": {
                            "type": "boolean",
                            "description": "Deliver prompt directly without invoking the LLM.",
                        },
                        "deliver": {
                            "type": "string",
                            "enum": ["silent", "chat", "voice"],
                            "description": "Where to deliver non-empty output.",
                        },
                        "toolset": {
                            "type": "string",
                            "description": "Toolset passed to the agent runner.",
                        },
                        "repeat_left": {
                            "type": "integer",
                            "description": "Remaining executions before auto-disabling.",
                        },
                    },
                    "required": ["action"],
                },
                "effect": "local",
                "tier": "none",
                "toolsets": ["voice", "work"],
                "run": _make_runner(jobs),
            },
        ],
    }
