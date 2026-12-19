"""Local procedural Markdown skills as a plugin feature.

The service owns the skills root and the background-review context; this
feature declares the ``skills`` model tool and forwards each call to it.
"""

from __future__ import annotations

from typing import Any

NAME = "skills"
ABOUT = "Local procedural Markdown skills."
NEEDS = ("skills",)


async def setup(k: Any) -> dict[str, Any]:
    skills = k.service("skills")

    async def run(call: Any, args: dict[str, Any]) -> str:
        return await skills.run(args)

    return {
        "tools": [
            {
                "name": "skills",
                "model": "skills",
                "about": (
                    "Manage local procedural Markdown skills stored on disk (separate "
                    "from hardware bodies). List, read full instructions or supporting "
                    "files, create, patch, update, remove, or manage supporting files "
                    "(references/, templates/, scripts/, assets/)."
                ),
                "params": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": [
                                "list",
                                "read",
                                "create",
                                "patch",
                                "update",
                                "remove",
                                "write_file",
                                "remove_file",
                            ],
                            "description": "Skill operation.",
                        },
                        "name": {"type": "string", "description": "Skill slug name."},
                        "category": {"type": "string", "description": "Optional category folder."},
                        "description": {"type": "string", "description": "Short one-line description."},
                        "content": {
                            "type": "string",
                            "description": "Markdown instructions body (create/update) or supporting file text (write_file).",
                        },
                        "file_path": {
                            "type": "string",
                            "description": (
                                "Relative path within the skill directory (for read, patch, write_file, "
                                "remove_file). Supporting writes/removals are restricted to references/, "
                                "templates/, scripts/, or assets/."
                            ),
                        },
                        "old_string": {
                            "type": "string",
                            "description": "Exact text to replace (for patch).",
                        },
                        "new_string": {
                            "type": "string",
                            "description": "Replacement text; empty string deletes the match (for patch).",
                        },
                        "replace_all": {
                            "type": "boolean",
                            "description": "Replace all occurrences in patch (default false).",
                            "default": False,
                        },
                    },
                    "required": ["action"],
                },
                "effect": "local",
                "tier": "none",
                "toolsets": ["voice"],
                "run": run,
            },
        ]
    }
