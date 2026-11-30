"""External skills — the agent's hands on its own machine.

Every skill follows one shape: {name, description, params, impl}. `params` is
a Pydantic args model — the single source of truth. The JSON Schema the LLM
binds is derived from it (`params.model_json_schema()`), so our own tools are
indistinguishable from MCP tools.

`shell` is the primary hand — full access to the agent's machine. The file
tools (read_file, write_file) stay legacy env tools with string args, because
the deterministic offline fallback planner (no LLM) drives them by string.
"""

from __future__ import annotations

from typing import Any

from sasori.skills.shell import SHELL_TOOL

# One registry of external skills. New skills are added here; the runtime reads
# this list and binds them for the LLM.
SKILLS: list[dict[str, Any]] = [
    SHELL_TOOL,
]


def skill_input_schema(tool: dict[str, Any]) -> dict[str, Any]:
    """JSON Schema for a skill's args, derived from its Pydantic params model."""
    return tool["params"].model_json_schema()


__all__ = [
    "SKILLS",
    "SHELL_TOOL",
    "skill_input_schema",
]
