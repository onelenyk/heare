"""Self-describing tool contract for ``heare.reactive.tools``.

Each built-in tool module exports ``TOOLS: tuple[ToolSpec, ...]`` with its
OpenAI schema, behavior flags, toolset membership, and async handler so adding
or removing a tool touches one file instead of ``schemas.py`` and ``toolbox.py``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from heare.core.forms import Memory
from heare.core.state import State
from heare.reactive.tools.ports import Plans, Reminders


@dataclass
class ToolContext:
    """Runtime dependencies passed to built-in tool handlers."""

    memory: Memory | None
    state: State
    reminders: Reminders | None
    now: Callable[[], float]
    plans: Plans | None
    pins: Any | None
    memory_tool: Any | None
    skills_dir: Path | None
    record_said: Callable[[str, str], Awaitable[None]] | None
    speak_aloud: Callable[[str], Awaitable[str]] | None = None
    subagent: Callable[[str, str], Awaitable[str]] | None = None
    subagents: Callable[[list[str], str], Awaitable[str]] | None = None
    worker: Callable[[str, str], Awaitable[str]] | None = None
    workers: Callable[[list[str], str], Awaitable[str]] | None = None
    merge: Callable[[str, str, str, str, str], Awaitable[str]] | None = None
    merge_rollback: Callable[[str, str, str, str], Awaitable[str]] | None = None
    work: Callable[[str, str, bool, int], Awaitable[str]] | None = None
    wait_work: Callable[[str, float], Awaitable[str]] | None = None
    stop_work: Callable[[str], Awaitable[str]] | None = None
    steer_work: Callable[[str, str], Awaitable[str]] | None = None
    resume_work: Callable[[str], Awaitable[str]] | None = None
    sent_in_turn: int = 0


ToolHandler = Callable[[dict[str, Any], ToolContext], Awaitable[str]]
EnabledCheck = Callable[[ToolContext], bool]


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Complete definition of one built-in model tool."""

    name: str
    description: str
    parameters: dict[str, Any]
    run: ToolHandler
    toolsets: frozenset[str] = field(default_factory=frozenset)
    read_only: bool = False
    acknowledging: bool = False
    # The person must say yes before this runs. Separate from acknowledging,
    # which only says the result needs no retelling: a reminder is worth
    # acknowledging but not worth a permission card.
    consent: bool = False
    in_lookup: bool = True
    enabled: EnabledCheck | None = None

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }
