"""External tools — the agent's hands on its own machine.

Every tool follows one shape: {name, description, inputSchema, impl}.
`inputSchema` is JSON Schema generated from the tool's Pydantic args model,
so our own tools are indistinguishable from MCP tools. `impl` is the callable
the runtime invokes. No string args_hint, no parallel description file.
"""

from __future__ import annotations

from sasori.skills.read_file import READ_FILE_TOOL
from sasori.skills.shell import SHELL_TOOL
from sasori.skills.write_file import WRITE_FILE_TOOL

# One registry of external tools. New tools are added here; the runtime reads
# this list and binds them for the LLM.
SKILLS: list[dict] = [
    SHELL_TOOL,
    READ_FILE_TOOL,
    WRITE_FILE_TOOL,
]

__all__ = ["SKILLS", "SHELL_TOOL", "READ_FILE_TOOL", "WRITE_FILE_TOOL"]
