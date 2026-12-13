"""Self-describing background loop contract for ``heare.reactive.loops``.

Each background loop module exports ``LOOPS: tuple[LoopSpec, ...]`` so adding
Loop 2, Loop 3, etc. takes one file without editing ``Core``, ``AgentLoop``,
or ``brain.py``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

TriggerKind = Literal["heard", "said"]
MessageDict = dict[str, Any]


class SessionNotes(Protocol):
    """Thread-safe/epoch-guarded scratchpad for background loop findings."""

    def get_all(self) -> dict[str, str]: ...

    def set_note(self, loop_name: str, text: str, *, epoch: int) -> bool: ...

    def clear_note(self, loop_name: str) -> None: ...

    def render(self) -> str: ...


class LoopContext(Protocol):
    """Read/write view passed to a background loop predicate and post-processor."""

    session_id: str
    epoch: int
    notes: SessionNotes

    def recent_messages(self, limit: int = 12) -> list[MessageDict]: ...


ShouldRun = Callable[[LoopContext], bool]
PostProcess = Callable[[str, LoopContext], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class LoopSpec:
    """Complete definition of one isolated background loop."""

    name: str
    description: str
    system_prompt: str
    toolset: str = "research"
    triggers: frozenset[TriggerKind] = field(default_factory=lambda: frozenset({"heard"}))
    debounce_s: float = 1.5
    cooldown_s: float = 10.0
    max_tool_steps: int = 4
    silent_token: str = "SILENT"
    should_run: ShouldRun | None = None
    on_result: PostProcess | None = None
    history_limit: int = 12
    steer_on_heard: bool = False
    announce: bool = False


class InMemorySessionNotes:
    """Epoch-guarded per-loop notes store injected into foreground ``[state]``."""

    def __init__(self) -> None:
        self._notes: dict[str, str] = {}
        self._epoch: int = 0

    @property
    def epoch(self) -> int:
        return self._epoch

    def bump_epoch(self) -> int:
        self._epoch += 1
        return self._epoch

    def get_all(self) -> dict[str, str]:
        return dict(self._notes)

    def set_note(self, loop_name: str, text: str, *, epoch: int) -> bool:
        if epoch != self._epoch:
            return False
        clean = text.strip()
        if not clean:
            self._notes.pop(loop_name, None)
            return True
        self._notes[loop_name] = clean
        return True

    def clear_note(self, loop_name: str) -> None:
        self._notes.pop(loop_name, None)

    def render(self) -> str:
        if not self._notes:
            return ""
        lines = [f"- [{name}] {text}" for name, text in self._notes.items()]
        return "[notes]\n" + "\n".join(lines) + "\n[/notes]"
