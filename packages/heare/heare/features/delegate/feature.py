"""Delegate 1-3 self-contained tasks to isolated sub-agents."""

from __future__ import annotations

from typing import Any

NAME = "delegate"
ABOUT = "Delegate tasks to sub-agents."
NEEDS = ("delegate",)


async def setup(k: Any) -> dict[str, Any]:
    delegate = k.service("delegate")

    async def run(call: Any, arguments: dict[str, Any]) -> str:
        raw_tasks = arguments.get("tasks")
        if raw_tasks is None and "task" in arguments:
            single = str(arguments.get("task") or "").strip()
            task_list = [single] if single else []
        elif isinstance(raw_tasks, str):
            single = raw_tasks.strip()
            task_list = [single] if single else []
        elif isinstance(raw_tasks, list):
            task_list = [
                t.strip() for t in raw_tasks if isinstance(t, str) and t.strip()
            ]
            if len(task_list) != len(raw_tasks):
                return "Failed: every entry in 'tasks' must be a non-empty string."
        else:
            task_list = []

        if not (1 <= len(task_list) <= 3):
            return "Failed: provide 1 to 3 non-empty tasks."

        profile = str(arguments.get("profile") or "work").strip() or "work"
        background = bool(arguments.get("background", False))
        try:
            return await delegate.run(
                task_list,
                profile=profile,
                background=background,
            )
        except ValueError as exc:
            return f"Failed: {exc}"

    return {
        "tools": [
            {
                "name": "delegate_task",
                "model": "delegate_task",
                "about": (
                    "Delegate 1 to 3 self-contained tasks to isolated sub-agents "
                    "(which run in parallel when multiple are given). Use 'research' "
                    "for read-only codebase search/review or 'work' for "
                    "coding/execution tasks. Set background=true to continue the "
                    "conversation immediately and receive a report when done."
                ),
                "params": {
                    "type": "object",
                    "properties": {
                        "tasks": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "maxItems": 3,
                            "description": (
                                "1 to 3 self-contained task descriptions. Multiple "
                                "tasks run in parallel and return a combined summary."
                            ),
                        },
                        "task": {
                            "type": "string",
                            "description": (
                                "Single task string alias when 'tasks' is omitted."
                            ),
                        },
                        "profile": {
                            "type": "string",
                            "enum": ["work", "research"],
                            "default": "work",
                            "description": (
                                "Sub-agent profile: 'work' (coding and execution "
                                "tools) or 'research' (strictly read-only inspection)."
                            ),
                        },
                        "background": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Run asynchronously in the background and announce "
                                "the result later instead of blocking the current turn."
                            ),
                        },
                    },
                },
                "effect": "local",
                "tier": "none",
                "toolsets": ["voice"],
                "run": run,
            }
        ]
    }
