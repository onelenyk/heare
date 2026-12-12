"""The small contracts between an orchestrator and its child runs.

They are plain JSON-shaped dataclasses: a child gets a ``TaskBrief``, a
parent gets an ``AgentResult``, and neither needs to know the other's loop.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

# The one budget a root run may hold: a WorkLoop's tree ceiling. The work tool
# and resume clamp to it, and the ledger never seeds more, so a run cannot
# outspend it however it is constructed.
MAX_ROOT_STEPS = 60
MAX_ROOT_RUNS = 8


@dataclass
class Budget:
    steps: int = 6
    seconds: float = 180.0
    tokens: int = 0
    cost: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TaskBrief:
    role: str
    goal: str
    context: str = ""
    scope: list[str] = field(default_factory=list)
    non_goals: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)
    acceptance: list[str] = field(default_factory=list)
    output_schema: str = "text"
    budget: Budget = field(default_factory=Budget)
    workspace: str = "read-only"
    parent_run_id: str = ""
    root_run_id: str = ""
    depth: int = 0
    # The repo a read-only child may inspect; empty means it has no local files.
    root: str = ""

    def prompt(self) -> str:
        lines = [f"Role: {self.role}", f"Goal: {self.goal}"]
        if self.context:
            lines.append(f"Context: {self.context}")
        if self.scope:
            lines.append("Scope: " + ", ".join(self.scope))
        if self.non_goals:
            lines.append("Non-goals: " + "; ".join(self.non_goals))
        if self.constraints:
            lines.append("Constraints: " + "; ".join(self.constraints))
        if self.acceptance:
            lines.append("Acceptance: " + "; ".join(self.acceptance))
        lines.append("The child has no conversation history; report only facts.")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["budget"] = self.budget.to_dict()
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskBrief":
        raw = dict(data)
        budget = raw.pop("budget", {})
        return cls(budget=Budget(**budget), **raw)


@dataclass
class AgentResult:
    role: str
    status: str = "done"
    summary: str = ""
    commit: str = ""
    files: list[dict[str, Any]] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)
    tests: list[dict[str, Any]] = field(default_factory=list)
    artifacts: list[str] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    model: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AgentResult":
        return cls(**data)
