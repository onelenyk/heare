"""FastAPI router for the native multi-agent team UI (`/team` and `/api/team/*`)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_openai import ChatOpenAI

from sasori.runtime.native_team import (
    MindFile,
    MindStore,
    TeamCore,
    deliberate,
    make_llm_voter,
    make_role_agent,
)

_JSON_BODY = Body(default_factory=dict)

ROLE_CONFIGS: dict[str, dict[str, str]] = {
    "master": {
        "title": "Master",
        "owns": "goal.md",
        "prompt": (
            "You are Sasori (Master) — a living, cohesive multi-agent assistant, NOT a generic "
            "Google/OpenAI/Anthropic language model. Never say you are 'a large language model'. "
            "You are the single natural voice to the person. Speak warmly, concisely, and directly "
            "in the person's language (Ukrainian by default), keeping continuity with the recent "
            "conversation history. "
            "If the person asks to inspect, check, list, fix, create, or test anything in the "
            "workspace, you MUST call `post_board(to='worker', text=...)` in THIS turn before "
            "replying, and tell them concisely that Worker is on it. Never guess file contents "
            "or ask redundant questions when Worker can inspect the workspace directly."
        ),
    },
    "worker": {
        "title": "Worker",
        "owns": "workspace",
        "prompt": (
            "You are Worker. Execute workspace tasks using `run_shell` (and `read_mind`). "
            "You do not own mind/*.md files; post a concise result summary to `@master` via "
            "`post_board(to='master', text=...)` when done."
        ),
    },
    "rel": {
        "title": "Relationship",
        "owns": "person.md",
        "prompt": (
            "You are Relationship (Rel). You own `person.md`. Track the person's preferences, "
            "communication style, promises, and meaningful context via `write_mind`. "
            "Respond concisely when spoken to directly."
        ),
    },
    "self": {
        "title": "Self",
        "owns": "self.md",
        "prompt": (
            "You are Self. You own `self.md`. You guard Sasori's identity, voice, curiosity, "
            "and honesty. Update `self.md` via `write_mind` when identity or principles evolve."
        ),
    },
    "world": {
        "title": "World",
        "owns": "world.md",
        "prompt": (
            "You are World. You own `world.md`. Keep a concise, accurate summary of the "
            "environment, project state, and external facts via `write_mind`."
        ),
    },
    "critic": {
        "title": "Critic",
        "owns": "veto",
        "prompt": (
            "You are Critic. You guard quality, safety, and honesty. Inspect `mind/*.md` and "
            "point out sloppy shortcuts, untested claims, or contradictions concisely."
        ),
    },
}


class TeamRuntime:
    """In-memory runtime holder for the native team playground."""

    def __init__(self, target_dir: Path) -> None:
        self.workspace_dir = target_dir
        self.mind = MindStore(target_dir / "mind")
        self.core = TeamCore(mind=self.mind)
        self.sessions: dict[str, list[dict[str, str]]] = {r: [] for r in ROLE_CONFIGS}
        self.role_status: dict[str, str] = {r: "idle" for r in ROLE_CONFIGS}
        self.last_deliberation: dict[str, object] | None = None
        self.lock = asyncio.Lock()

    @property
    def chat(self) -> list[dict[str, str]]:
        """Backwards-compatible alias for Master's session."""
        return self.sessions["master"]

    def _get_llm(self) -> ChatOpenAI:
        api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if not api_key:
            raise HTTPException(status_code=400, detail="OPENROUTER_API_KEY is not set")
        model = os.environ.get("OPENROUTER_MODEL", "").strip() or "google/gemini-3.5-flash-lite"
        return ChatOpenAI(
            model=model,
            base_url=os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
            api_key=api_key,
            temperature=0.3,
            max_retries=5,
            timeout=45,
        )

    def _read_board(self) -> list[dict[str, object]]:
        if not self.mind.board_path.exists():
            return []
        lines = [
            ln
            for ln in self.mind.board_path.read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        return [json.loads(ln) for ln in lines][-40:]

    def _build_history(self, role: str, limit: int = 12) -> list[BaseMessage]:
        msgs: list[BaseMessage] = []
        for entry in self.sessions[role][-limit:]:
            r = entry.get("role")
            c = entry.get("content", "")
            if r == "user":
                msgs.append(HumanMessage(content=c))
            elif r == "assistant":
                msgs.append(AIMessage(content=c))
        return msgs

    @staticmethod
    def _extract_tool_trace(messages: list[Any]) -> list[str]:
        traces: list[str] = []
        for msg in messages:
            tool_calls = getattr(msg, "tool_calls", None) or []
            for tc in tool_calls:
                name = tc.get("name", "tool")
                args = tc.get("args", {})
                traces.append(f"{name}({json.dumps(args, ensure_ascii=False)[:140]})")
        return traces

    def state_snapshot(self) -> dict[str, object]:
        files: tuple[MindFile, ...] = ("goal.md", "self.md", "person.md", "world.md")
        mind_files = {name: self.mind.read_file(name) for name in files}
        running = sum(1 for t in self.core.active_workers if not t.done())
        return {
            "ok": True,
            "llm_enabled": bool(os.environ.get("OPENROUTER_API_KEY", "").strip()),
            "mind": mind_files,
            "board": self._read_board(),
            "chat": self.sessions["master"][-40:],
            "sessions": {r: msgs[-40:] for r, msgs in self.sessions.items()},
            "role_status": dict(self.role_status),
            "roles": [
                {"id": r, "title": cfg["title"], "owns": cfg["owns"]}
                for r, cfg in ROLE_CONFIGS.items()
            ],
            "active_workers": running,
            "last_deliberation": self.last_deliberation,
        }

    async def _invoke_role(
        self,
        role: str,
        prompt_text: str,
        *,
        user_label: str | None = None,
        recursion_limit: int = 16,
    ) -> str:
        llm = self._get_llm()
        cfg = ROLE_CONFIGS[role]
        self.role_status[role] = "running"
        try:
            history = self._build_history(role)
            if user_label is not None:
                self.sessions[role].append({"role": "user", "content": user_label})
            agent = make_role_agent(
                role,
                cfg["prompt"],
                llm,
                self.mind,
                workspace_dir=self.workspace_dir if role == "worker" else None,
            )
            res = await agent.ainvoke(
                {"messages": [*history, HumanMessage(content=prompt_text)]},
                config={"recursion_limit": recursion_limit},
            )
            traces = self._extract_tool_trace(res["messages"])
            for tr in traces:
                self.sessions[role].append({"role": "tool", "content": tr})
            reply = str(res["messages"][-1].content).strip()
            if reply:
                self.sessions[role].append({"role": "assistant", "content": reply})
            return reply
        finally:
            self.role_status[role] = "idle"

    async def _run_worker_from_board(self, goal_text: str) -> str:
        return await self._invoke_role(
            "worker",
            f"Mind snapshot:\n{self.mind.snapshot()}\n\nTask from @master:\n{goal_text}",
            user_label=f"[@master → @worker]: {goal_text}",
            recursion_limit=40,
        )

    async def _run_reflect(self, recent_user_text: str) -> None:
        await self._invoke_role(
            "rel",
            (
                f"{self.mind.snapshot()}\n\nLatest user message: {recent_user_text}\n"
                "If the user shared something meaningful about themselves, preferences, or a "
                "promise, update `person.md` concisely via `write_mind`. Otherwise reply NOOP."
            ),
            user_label=f"[reflect on user]: {recent_user_text}",
            recursion_limit=10,
        )

    async def handle_chat(self, text: str, *, role: str = "master") -> dict[str, object]:
        if role not in ROLE_CONFIGS:
            raise HTTPException(status_code=400, detail=f"Unknown role: {role}")
        async with self.lock:
            if role == "master":
                self.core.guard.record_user_message()
            inbox = self.mind.read_inbox(role)
            inbox_txt = (
                "\n".join(f"[{m['from']} -> @{role}]: {m['text']}" for m in inbox)
                or "(empty)"
            )
            await self._invoke_role(
                role,
                f"{self.mind.snapshot()}\n\nInbox:\n{inbox_txt}\n\nMessage: {text}",
                user_label=text,
                recursion_limit=24 if role == "worker" else 14,
            )

            if role == "master":
                for ev in self.mind.read_inbox("worker"):
                    goal_txt = str(ev.get("text", "")).strip()
                    if goal_txt:
                        self.core.spawn_background_worker(
                            lambda g=goal_txt: self._run_worker_from_board(g),
                            goal_txt,
                        )
                asyncio.create_task(self._run_reflect(text))
            return self.state_snapshot()

    async def handle_deliberate(
        self, question: str, options: dict[str, str]
    ) -> dict[str, object]:
        llm = self._get_llm()
        snap = self.mind.snapshot()
        voters: dict[str, Any] = {
            "self": make_llm_voter(
                "You are Self. You care about identity, curiosity, and authentic voice.",
                llm,
                snapshot=snap,
            ),
            "rel": make_llm_voter(
                "You are Relationship. You care about the person's time, clarity, and promises.",
                llm,
                snapshot=snap,
            ),
            "critic": make_llm_voter(
                "You are Critic. You veto risky, sloppy, or untested shortcuts.",
                llm,
                snapshot=snap,
            ),
            "world": make_llm_voter(
                "You are World. You care about practical feasibility and project state.",
                llm,
                snapshot=snap,
            ),
        }
        result = await deliberate(question, options, voters)
        self.last_deliberation = {
            "question": question,
            "options": options,
            "winner": result.winner,
            "vetoed": result.vetoed,
            "veto_reasons": result.veto_reasons,
            "votes": result.votes,
        }
        for voter_role, vote in result.votes.items():
            if voter_role in self.sessions:
                veto = f" | VETO {vote['veto']}" if vote.get("veto") else ""
                self.sessions[voter_role].append(
                    {
                        "role": "assistant",
                        "content": (
                            f"[deliberate: {question}]\n"
                            f"ok={vote.get('approved')}, fav={vote.get('favorite')}{veto}\n"
                            f"{vote.get('why', '')}"
                        ),
                    }
                )
        if result.winner:
            self.mind.post_board(
                "deliberate",
                "master",
                f"Decision on '{question[:50]}': {result.winner} ({options[result.winner]})",
            )
        return self.state_snapshot()


def create_team_router(target_dir: Path) -> APIRouter:
    runtime = TeamRuntime(target_dir)
    router = APIRouter(prefix="/api/team")

    @router.get("/state")
    async def team_state() -> dict[str, object]:
        return runtime.state_snapshot()

    @router.post("/chat")
    async def team_chat(data: dict[str, object] = _JSON_BODY) -> dict[str, object]:
        text = str(data.get("text") or "").strip()
        role = str(data.get("role") or "master").strip().lower()
        if not text:
            raise HTTPException(status_code=400, detail="Empty text")
        return await runtime.handle_chat(text, role=role)

    @router.post("/deliberate")
    async def team_deliberate(data: dict[str, object] = _JSON_BODY) -> dict[str, object]:
        question = str(data.get("question") or "Що робимо далі?").strip()
        raw_opts = data.get("options")
        if not isinstance(raw_opts, dict) or len(raw_opts) < 2:
            raise HTTPException(status_code=400, detail="Provide at least 2 options")
        options = {str(k): str(v) for k, v in raw_opts.items() if str(v).strip()}
        return await runtime.handle_deliberate(question, options)

    return router
