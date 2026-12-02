"""Native multi-agent cognitive core over shared Markdown files and a board.

"Many Hermes-es in one": each role owns its own bounded `.md` file in `mind/`,
reads the full snapshot, coordinates via `@mention` posts on `board.jsonl`, and
resolves crossroads via blind parallel voting (`deliberate`) with veto power.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool
from langgraph.prebuilt import create_react_agent
from pydantic import BaseModel, Field

MindFile = Literal["goal.md", "self.md", "person.md", "world.md"]

ROLE_OWNERS: dict[str, MindFile] = {
    "master": "goal.md",
    "self": "self.md",
    "rel": "person.md",
    "world": "world.md",
}

DEFAULT_MIND_TEMPLATES: dict[MindFile, str] = {
    "goal.md": "# Поточна мета\n- Тримати живий контакт і розвивати проєкт.\n",
    "self.md": "# Хто я\n- Живий, лаконічний, чесний, без канцеляриту.\n",
    "person.md": "# Співрозмовник\n- Любить стислі відповіді по суті.\n",
    "world.md": "# Середовище\n- Початковий стан.\n",
}


class MindStore:
    """File-centric shared state (`mind/*.md`, `skills/*.md`, `board.jsonl`)."""

    def __init__(self, root: Path, *, max_chars: int = 2200) -> None:
        self.root = root
        self.max_chars = max_chars
        self.board_path = root / "board.jsonl"
        self.skills_dir = root / "skills"
        self.ensure_initialized()

    def ensure_initialized(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        for name, default_text in DEFAULT_MIND_TEMPLATES.items():
            path = self.root / name
            if not path.exists():
                path.write_text(default_text, encoding="utf-8")

    def read_file(self, filename: MindFile) -> str:
        return (self.root / filename).read_text(encoding="utf-8")

    def write_file(self, role: str, filename: MindFile, content: str) -> tuple[bool, str]:
        owner = ROLE_OWNERS.get(role)
        if owner != filename:
            return False, f"Denied: role '{role}' cannot write '{filename}' (owns '{owner}')."
        bounded = content.strip()[: self.max_chars] + "\n"
        (self.root / filename).write_text(bounded, encoding="utf-8")
        return True, f"Updated {filename} ({len(bounded)} chars)."

    def snapshot(self) -> str:
        """Render all core mind files as one compact context block."""
        sections = [
            f"=== {name} ===\n{self.read_file(name).strip()}"
            for name in ("goal.md", "self.md", "person.md", "world.md")
        ]
        return "\n\n".join(sections)

    def write_skill(self, name: str, markdown: str) -> str:
        safe = "".join(c for c in name.lower() if c.isalnum() or c in "-_").strip("-_") or "skill"
        target = self.skills_dir / f"{safe}.md"
        target.write_text(markdown.strip()[:4000] + "\n", encoding="utf-8")
        return f"Saved skill mind/skills/{safe}.md"

    def post_board(
        self, from_role: str, to_role: str, text: str, refs: list[str] | None = None
    ) -> dict[str, object]:
        event: dict[str, object] = {
            "id": uuid4().hex[:10],
            "ts": round(time.time(), 3),
            "from": from_role,
            "to": to_role.lstrip("@"),
            "text": text.strip(),
            "refs": list(refs or []),
            "read_by": [],
        }
        with self.board_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def read_inbox(self, role: str, *, mark_read: bool = True) -> list[dict[str, object]]:
        if not self.board_path.exists():
            return []
        lines = [ln for ln in self.board_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        events = [json.loads(ln) for ln in lines]
        inbox: list[dict[str, object]] = []
        changed = False
        for ev in events:
            target = str(ev.get("to", ""))
            read_by = list(ev.get("read_by", []))
            if target in (role, "all") and role not in read_by:
                inbox.append(dict(ev))
                if mark_read:
                    read_by.append(role)
                    ev["read_by"] = read_by
                    changed = True
        if changed:
            self.board_path.write_text(
                "\n".join(json.dumps(ev, ensure_ascii=False) for ev in events) + "\n",
                encoding="utf-8",
            )
        return inbox


class Vote(BaseModel):
    """Structured blind vote from one cognitive role."""

    approved: list[str] = Field(
        default_factory=list,
        description="Option keys you approve/like, e.g. ['A', 'C'].",
    )
    favorite: str | None = Field(
        default=None,
        description="Single favorite option key, if any.",
    )
    veto: str | None = Field(
        default=None,
        description="Option key you veto due to risk or conflict, else null.",
    )
    why: str = Field(default="", description="One concise sentence explaining your vote.")


VoterFn = Callable[[str], Awaitable[Vote]]


@dataclass(frozen=True)
class DeliberationResult:
    winner: str | None
    vetoed: list[str]
    veto_reasons: dict[str, str]
    votes: dict[str, dict[str, object]]


async def deliberate(
    question: str,
    options: dict[str, str],
    voters: dict[str, VoterFn],
) -> DeliberationResult:
    """Run parallel blind voting across roles and pick highest-approval non-vetoed option."""
    opts_text = "\n".join(f"{k}: {v}" for k, v in options.items())
    prompt = f"Question: {question}\nOptions:\n{opts_text}"

    names = list(voters.keys())
    raw_votes = await asyncio.gather(*(voters[name](prompt) for name in names))
    paired = dict(zip(names, raw_votes, strict=True))

    vetoed: set[str] = set()
    veto_reasons: dict[str, str] = {}
    for name, vote in paired.items():
        if vote.veto in options:
            vetoed.add(vote.veto)
            veto_reasons[f"{name}->{vote.veto}"] = vote.why

    candidates = [k for k in options if k not in vetoed]
    winner: str | None = None
    if candidates:
        winner = max(
            candidates,
            key=lambda k: (
                sum(1 for v in paired.values() if k in v.approved),
                sum(1 for v in paired.values() if v.favorite == k),
            ),
        )

    return DeliberationResult(
        winner=winner,
        vetoed=sorted(vetoed),
        veto_reasons=veto_reasons,
        votes={name: vote.model_dump() for name, vote in paired.items()},
    )


def make_llm_voter(role_prompt: str, llm: Any, *, snapshot: str = "") -> VoterFn:
    """Build a blind structured-output VoterFn from a LangChain chat model."""
    structured = llm.with_structured_output(Vote)

    async def _vote(prompt: str) -> Vote:
        full_prompt = f"{snapshot}\n\n{prompt}" if snapshot else prompt
        return await structured.ainvoke(
            [
                SystemMessage(content=f"{role_prompt}\nVote blindly and honestly."),
                HumanMessage(content=full_prompt),
            ]
        )

    return _vote


def make_role_agent(
    role: str,
    system_prompt: str,
    llm: Any,
    mind: MindStore,
    *,
    workspace_dir: Path | None = None,
) -> Any:
    """Create a LangGraph ReAct agent scoped to its own file and role tools."""

    @tool
    def read_mind(filename: MindFile) -> str:
        """Read one of the shared mind/*.md files."""
        return mind.read_file(filename)

    @tool
    def write_mind(filename: MindFile, content: str) -> str:
        """Update your own mind file (writes to other roles' files are denied)."""
        _, msg = mind.write_file(role, filename, content)
        return msg

    @tool
    def post_board(to: str, text: str, refs: list[str] | None = None) -> str:
        """Send a short @mention signal to another role. Never post empty acknowledgements."""
        ev = mind.post_board(role, to, text, refs=refs)
        return f"Posted {ev['id']} to @{to.lstrip('@')}"

    @tool
    def run_shell(command: str) -> str:
        """Execute a shell command in the workspace (worker role only)."""
        cwd = workspace_dir or mind.root
        try:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=20,
            )
            out = (proc.stdout + proc.stderr).strip()
            return f"exit={proc.returncode}\n{out[:2000]}"
        except subprocess.TimeoutExpired:
            return "exit=-1\nCommand timed out after 20s. Run only local workspace commands."

    tools: list[Any] = [read_mind, post_board]
    if role in ROLE_OWNERS:
        tools.append(write_mind)
    if role == "worker":
        tools.append(run_shell)

    return create_react_agent(llm, tools=tools, prompt=system_prompt)


@dataclass
class ProactivityGuard:
    """Minimal tact guardrails for autonomous outreach without heavy state math."""

    max_outreaches_per_silence: int = 1
    outreaches_since_user: int = 0
    quiet_hours: tuple[int, int] = (23, 7)

    def record_user_message(self) -> None:
        self.outreaches_since_user = 0

    def can_reach_out(self, *, hour: int) -> bool:
        start, end = self.quiet_hours
        in_quiet = (hour >= start or hour < end) if start > end else (start <= hour < end)
        if in_quiet:
            return False
        return self.outreaches_since_user < self.max_outreaches_per_silence

    def record_outreach(self) -> None:
        self.outreaches_since_user += 1


@dataclass
class TeamCore:
    """Minimal orchestrator for the native multi-agent team."""

    mind: MindStore
    guard: ProactivityGuard = field(default_factory=ProactivityGuard)
    active_workers: list[asyncio.Task[None]] = field(default_factory=list)

    def spawn_background_worker(self, runner: Callable[[], Awaitable[str]], goal: str) -> None:
        async def _job() -> None:
            result = await runner()
            self.mind.post_board("worker", "master", f"Done ({goal[:60]}): {result[:200]}")

        self.active_workers.append(asyncio.create_task(_job()))
