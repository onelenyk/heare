"""External tools — the agent's hands on its own machine.

Every tool follows one shape: {name, description, params, impl}.
`params` is a Pydantic args model — the single source of truth. The JSON
Schema the LLM binds is derived from it (`params.model_json_schema()`), so
our own tools are indistinguishable from MCP tools. No string args_hint, no
parallel description file.
"""

from __future__ import annotations

from typing import Any

from sasori.skills.read_file import READ_FILE_TOOL
from sasori.skills.shell import SHELL_TOOL
from sasori.skills.write_file import WRITE_FILE_TOOL

# One registry of external tools. New tools are added here; the runtime reads
# this list and binds them for the LLM.
SKILLS: list[dict[str, Any]] = [
    SHELL_TOOL,
    READ_FILE_TOOL,
    WRITE_FILE_TOOL,
]


def skill_input_schema(tool: dict[str, Any]) -> dict[str, Any]:
    """JSON Schema for a tool's args, derived from its Pydantic params model."""
    return tool["params"].model_json_schema()


__all__ = [
    "SKILLS",
    "SHELL_TOOL",
    "READ_FILE_TOOL",
    "WRITE_FILE_TOOL",
    "skill_input_schema",
]
