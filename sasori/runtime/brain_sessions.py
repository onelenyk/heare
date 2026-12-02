"""Per-session Brain container and manager decoupled from DevSandboxRunner."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from sasori.core.llm_openrouter import OpenRouterClient
from sasori.core.ports import LocalJsonStateStore
from sasori.core.proactive import ProactiveAgent
from sasori.runtime.monitor import MergeGate, ResponsibilityLoop
from sasori.runtime.workers import WorkerDispatcher
from sasori.sandbox.dev_sandbox import DevSandboxEnv
from sasori.sandbox.digital_habitat import DigitalHabitatEnv
from sasori.sandbox.life_world import LifeWorldEnv

if TYPE_CHECKING:
    from sasori.runtime.graph import LangGraphAgentRunner

_VALID_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
_VALID_BRAIN_MODES = ("free_life", "life_sim", "habitat")


def normalize_brain_mode(raw: str | None, *, default: str = "free_life") -> str:
    """Validate and normalize brain session mode ('free_life' or 'life_sim')."""
    val = (raw or "").strip().lower()
    if not val:
        return default
    if val not in _VALID_BRAIN_MODES:
        raise ValueError(f"Invalid brain mode: {raw!r}")
    return val


def sanitize_session_id(raw: str | None, *, default: str = "default") -> str:
    """Validate and normalize a session or tenant identifier, rejecting path traversal."""
    val = (raw or "").strip()
    if not val:
        return default
    if ".." in val or "/" in val or "\\" in val or "\x00" in val:
        raise ValueError(f"Invalid identifier: {val!r}")
    if not _VALID_ID_RE.match(val):
        raise ValueError(f"Invalid identifier: {val!r}")
    return val


def _default_session_statuses() -> dict[str, dict[str, object]]:
    return {
        "master": {"role": "master", "status": "idle", "detail": "ready"},
        "monitor": {"role": "spectrum", "status": "SILENT", "detail": "deterministic"},
        "critic": {"role": "spectrum", "status": "SILENT", "detail": "trajectory"},
        "self": {"role": "responsibility", "status": "SILENT", "rev": 0},
        "rel": {"role": "responsibility", "status": "SILENT", "rev": 0},
        "world": {"role": "responsibility", "status": "SILENT", "rev": 0},
    }


@dataclass
class BrainSession:
    """Dedicated per-session container for an independent Brain instance."""

    session_id: str
    tenant_id: str
    session_dir: Path
    agent: ProactiveAgent
    env: DevSandboxEnv | LifeWorldEnv | DigitalHabitatEnv
    mode: str = "free_life"
    persona: str = "pragmatic"
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    step_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    history: list[dict[str, object]] = field(default_factory=list)
    seq: int = 0
    reflected: bool = False
    heartbeat_task: asyncio.Task[None] | None = None
    monitor_task: asyncio.Task[None] | None = None
    critic_task: asyncio.Task[None] | None = None
    gate: MergeGate = field(default_factory=MergeGate)
    workers: WorkerDispatcher = field(default_factory=WorkerDispatcher)
    responsibility: ResponsibilityLoop = field(default_factory=ResponsibilityLoop)
    session_statuses: dict[str, dict[str, object]] = field(
        default_factory=_default_session_statuses
    )
    last_handoff: str = ""
    pending_handoff: str = ""
    last_inner: str = ""
    last_error: str = ""

    @property
    def heartbeat_running(self) -> bool:
        """Whether the background heartbeat loop is currently active."""
        return self.heartbeat_task is not None and not self.heartbeat_task.done()

    def thread_id(self) -> str:
        """Return the LangGraph checkpoint thread identifier for this session."""
        return f"brain:{self.tenant_id}:{self.session_id}:{self.seq}"

    def build_handoff(
        self,
        *,
        from_thread: str,
        to_thread: str,
        tail_messages: list[dict[str, str]] | None = None,
        handoff_thought: str = "",
    ) -> str:
        """Build a compact [handoff] message preserving voice, will, and active workers."""
        will = self.agent.umwelt.will
        exemplars = list(getattr(self.agent, "recent_says", []))[-3:]
        active = self.workers.active_jobs()
        lines = [
            f"[handoff from={from_thread} to={to_thread}]",
            f"will: mode={will.mode}; commitment={will.commitment}",
        ]
        if exemplars:
            lines.append("voice_exemplars:")
            for ex in exemplars:
                lines.append(f"- «{ex}»")
        if active:
            lines.append("active_workers:")
            for job in active:
                lines.append(f"- {job.job_id}: {job.goal}")
        if tail_messages:
            lines.append("recent_dialogue:")
            for msg in tail_messages[-4:]:
                role = msg.get("role", "user")
                text = " ".join(str(msg.get("content", "")).split())[:200]
                lines.append(f"- {role}: {text}")
        if handoff_thought.strip():
            lines.append(f"handoff_thought: {handoff_thought.strip()}")
        lines.append("[/handoff]")
        return "\n".join(lines)

    def rollover(
        self,
        *,
        gate: object | None = None,
        tail_messages: list[dict[str, str]] | None = None,
        handoff_thought: str = "",
    ) -> str:
        """Advance to a fresh append-only Master segment without mutating old history."""
        prev_thread = self.thread_id()
        self.seq += 1
        next_thread = self.thread_id()
        advance_fn = getattr(gate, "advance_epoch", None)
        if callable(advance_fn):
            advance_fn(new_user_turn=False)
        handoff = self.build_handoff(
            from_thread=prev_thread,
            to_thread=next_thread,
            tail_messages=tail_messages,
            handoff_thought=handoff_thought,
        )
        self.last_handoff = handoff
        self.pending_handoff = handoff
        return handoff

    def reset(self, mode: str | None = None) -> None:
        """Reset environment, history, and agent transient state for a fresh episode."""
        if mode is not None:
            self.mode = normalize_brain_mode(mode, default=self.mode)
        if self.mode == "habitat":
            self.env = DigitalHabitatEnv(
                self.session_dir / "workspace",
                self.session_dir / "habitat",
            )
        elif self.mode == "life_sim":
            self.env = LifeWorldEnv(self.session_dir / "workspace", self.session_dir / "life")
            self.env.life.reset()
        else:
            self.env = DevSandboxEnv(self.session_dir / "workspace", scenario_id="free_life")
        if hasattr(self.env, "max_ticks"):
            self.env.max_ticks = 0
        self.history.clear()
        self.reflected = False
        self.seq += 1
        self.gate = MergeGate()
        self.responsibility = ResponsibilityLoop()
        self.session_statuses = _default_session_statuses()
        self.last_handoff = ""
        self.pending_handoff = ""
        self.last_inner = ""
        self.last_error = ""
        self.agent.recent_actions.clear()
        self.agent.recent_says.clear()
        self.agent.last_tool_result = ""
        self.agent.failed_actions = 0
        self.agent.personal_goal = ""
        self.agent.self_goal = ""
        soul_obj = getattr(self.agent, "soul", None)
        if soul_obj is not None and hasattr(soul_obj, "reset"):
            soul_obj.reset()
        wm_obj = getattr(self.agent, "world_model", None)
        if wm_obj is not None and hasattr(wm_obj, "reset"):
            wm_obj.reset()
        umwelt_obj = getattr(self.agent, "umwelt", None)
        if umwelt_obj is not None and hasattr(umwelt_obj, "reset"):
            umwelt_obj.reset()
        cg_obj = getattr(self.agent, "context_graph", None)
        if cg_obj is not None and hasattr(cg_obj, "reset"):
            cg_obj.reset()
        budget_obj = getattr(self.agent.core, "budget", None)
        if budget_obj is not None:
            budget_obj.spent_fast_usd = 0.0
            budget_obj.spent_slow_usd = 0.0
            budget_obj.spent_motor_usd = 0.0
            self.agent.capsule.save_budget(budget_obj)

    async def stop_heartbeat(self) -> None:
        """Cancel and await the session's background heartbeat task if running."""
        task = self.heartbeat_task
        self.heartbeat_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def stop_monitor(self) -> None:
        """Cancel and await the session's background monitor loop if running."""
        task = self.monitor_task
        self.monitor_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def stop_critic(self) -> None:
        """Cancel and await the session's background critic loop if running."""
        task = self.critic_task
        self.critic_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def stop_workers(self) -> None:
        """Cancel all running background worker jobs for this session."""
        await self.workers.cancel_all()

    def seed_repo(self) -> int:
        """Copy this project's own source tree into the session workspace.

        The agent then works on a private copy of its own code — the real
        sasori/ checkout is never touched. The source is copied under a
        `sasori/` wrapper (so `from sasori.core import …` resolves) and a
        pytest.ini pins `pythonpath` + `asyncio_mode`, so `run_tests` imports
        and exercises the copy, not the installed package.
        Returns the number of files copied.
        """
        import shutil as _shutil

        import sasori as _sasori

        src = Path(_sasori.__file__).resolve().parent
        pkg = self.env.workspace_dir / "sasori"
        if self.env.workspace_dir.exists():
            _shutil.rmtree(self.env.workspace_dir)
        pkg.mkdir(parents=True, exist_ok=True)
        copied = 0
        for p in sorted(src.rglob("*.py")):
            if "__pycache__" in p.parts or p.name.startswith("."):
                continue
            rel = p.relative_to(src)
            target = pkg / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            _shutil.copy2(p, target)
            copied += 1
        (self.env.workspace_dir / "pytest.ini").write_text(
            "[pytest]\n"
            "pythonpath = .\n"
            "asyncio_mode = auto\n"
            "addopts = -p no:cacheprovider\n",
            encoding="utf-8",
        )
        return copied

    def record_life_step(self, res: dict[str, object]) -> None:
        """Record native tool actions on LifeWorldEnv if not already recorded by env.step."""
        if not isinstance(self.env, LifeWorldEnv):
            return
        action = str(res.get("action") or "")
        if action in ("remember", "create_puppet"):
            self.env.life.record_tick(action, bool(res.get("ok", False)))

    def snapshot_unlocked(self) -> dict[str, object]:
        """Return a defensive-copy snapshot of the session state. Caller must hold self.lock."""
        files_content: dict[str, str] = {}
        if self.env.workspace_dir.is_dir():
            for p in sorted(self.env.workspace_dir.rglob("*.py")):
                if "__pycache__" not in p.parts:
                    files_content[str(p.relative_to(self.env.workspace_dir))] = p.read_text(
                        encoding="utf-8"
                    )

        puppets = [t.name for t in self.agent.native_tools() if t.source == "puppet"]
        soul_obj = getattr(self.agent, "soul", None)
        soul_snap = (
            dict(soul_obj.snapshot())
            if soul_obj is not None and hasattr(soul_obj, "snapshot")
            else {}
        )
        core_obj = getattr(self.agent, "core", None)
        budget_obj = getattr(core_obj, "budget", None) if core_obj is not None else None
        budget_dict = (
            dict(budget_obj.to_dict())
            if budget_obj is not None and hasattr(budget_obj, "to_dict")
            else {}
        )

        return {
            "session_id": self.session_id,
            "tenant_id": self.tenant_id,
            "mode": self.mode,
            "persona": self.persona,
            "scenario_id": getattr(
                self.env,
                "scenario_id",
                "life_sim" if self.mode == "life_sim" else "free_life",
            ),
            "tick": self.env.tick,
            "heartbeat_running": self.heartbeat_running,
            "last_error": self.last_error,
            "last_event": getattr(
                self.env,
                "last_event",
                getattr(getattr(self.env, "dev_env", None), "last_event", ""),
            ),
            "self_goal": self.agent.self_goal,
            "soul": soul_snap,
            "umwelt": (
                self.agent.umwelt.snapshot()
                if hasattr(self.agent, "umwelt")
                else None
            ),
            "context_graph": (
                self.agent.context_graph.snapshot()
                if hasattr(self.agent, "context_graph")
                else None
            ),
            "world_model": (
                self.agent.world_model.snapshot()
                if hasattr(self.agent, "world_model")
                else None
            ),
            "life": self.env.life.snapshot() if hasattr(self.env, "life") else None,
            "habitat": (
                self.env.habitat_snapshot()
                if isinstance(self.env, DigitalHabitatEnv)
                else None
            ),
            "puppets": list(puppets),
            "playbook": list(self.agent.playbook.to_list()[:10]),
            "self_config": dict(self.agent.self_config.to_dict()),
            "files": files_content,
            "history": [dict(item) for item in self.history[-12:]],
            "budget": budget_dict,
        }

    async def snapshot(
        self,
        graph_runner: LangGraphAgentRunner | None = None,
        *,
        profile: str = "lite",
        llm_enabled: bool = False,
    ) -> dict[str, object]:
        """Acquire session lock, take a defensive snapshot, and attach LangGraph thread state."""
        async with self.lock:
            snap = self.snapshot_unlocked()
            tid = self.thread_id()

        pinned_invariants: list[object] = []
        compacted_summary = ""
        if graph_runner is not None:
            thread_state = await graph_runner.get_thread_state(tid)
            if thread_state:
                raw_pinned = thread_state.get("pinned_invariants")
                if isinstance(raw_pinned, list):
                    pinned_invariants = list(raw_pinned)
                compacted_summary = str(thread_state.get("compacted_summary") or "")

        snap["profile"] = profile
        snap["llm_enabled"] = llm_enabled
        snap["pinned_invariants"] = pinned_invariants
        snap["compacted_summary"] = compacted_summary
        return snap


class BrainSessionManager:
    """Manages isolated BrainSession instances keyed by sanitized session_id."""

    def __init__(self, root_dir: Path, *, openrouter_active: bool = True) -> None:
        self.root_dir = root_dir
        self.openrouter_active = openrouter_active
        self._sessions: dict[str, BrainSession] = {}
        self._client: OpenRouterClient | None = None
        # One shared store for every session and their delegated sub-agents:
        # shared_write/shared_read are the team's single source of truth.
        self.shared_store = LocalJsonStateStore(root_dir / "shared")
        if openrouter_active and os.environ.get("OPENROUTER_API_KEY", "").strip():
            self._client = OpenRouterClient()

    def get_or_create(
        self,
        session_id: str = "default",
        tenant_id: str = "default",
        mode: str = "free_life",
        persona: str = "pragmatic",
    ) -> BrainSession:
        """Return an existing BrainSession or create a new isolated one."""
        sid = sanitize_session_id(session_id, default="default")
        tid = sanitize_session_id(tenant_id, default="default")
        norm_mode = normalize_brain_mode(mode, default="free_life")
        existing = self._sessions.get(sid)
        if existing is not None:
            return existing

        root_resolved = self.root_dir.resolve()
        session_dir = (self.root_dir / tid / sid).resolve()
        if session_dir != root_resolved and root_resolved not in session_dir.parents:
            raise ValueError(f"Session path escapes root directory: {sid!r}")

        if mode == "free_life":
            if (session_dir / "habitat" / "habitat_state.json").is_file():
                norm_mode = "habitat"
            elif (session_dir / "life" / "life.json").is_file():
                norm_mode = "life_sim"

        env: DevSandboxEnv | LifeWorldEnv | DigitalHabitatEnv
        if norm_mode == "habitat":
            env = DigitalHabitatEnv(
                session_dir / "workspace",
                session_dir / "habitat",
                preserve_existing=True,
            )
        elif norm_mode == "life_sim":
            env = LifeWorldEnv(
                session_dir / "workspace",
                session_dir / "life",
                preserve_existing=True,
            )
        else:
            env = DevSandboxEnv(
                session_dir / "workspace",
                scenario_id="free_life",
                preserve_existing=True,
            )
        if hasattr(env, "max_ticks"):
            env.max_ticks = 0
        agent = ProactiveAgent(
            f"Sasori-Brain-{sid}",
            session_dir / "agent",
            persona=persona,
            personal_goal="",
            client=self._client,
            state_store=self.shared_store,
        )
        session = BrainSession(
            session_id=sid,
            tenant_id=tid,
            session_dir=session_dir,
            agent=agent,
            env=env,
            mode=norm_mode,
            persona=persona,
        )
        self._sessions[sid] = session
        return session

    def list_sessions(self) -> list[dict[str, object]]:
        """Return lightweight metadata for all active Brain sessions."""
        return [
            {
                "session_id": sess.session_id,
                "tenant_id": sess.tenant_id,
                "mode": sess.mode,
                "persona": sess.persona,
                "tick": sess.env.tick,
                "heartbeat_running": sess.heartbeat_running,
                "last_error": sess.last_error,
            }
            for sess in self._sessions.values()
        ]

    def delete_session(self, session_id: str) -> bool:
        """Cancel heartbeat, close agent, and remove a session if it exists."""
        try:
            sid = sanitize_session_id(session_id, default="")
        except ValueError:
            return False
        if not sid:
            return False
        sess = self._sessions.pop(sid, None)
        if sess is None:
            return False
        if sess.heartbeat_task is not None and not sess.heartbeat_task.done():
            sess.heartbeat_task.cancel()
        sess.agent.close()
        return True

    async def aclose(self) -> None:
        """Stop all session heartbeats and close all ProactiveAgent instances."""
        sessions = list(self._sessions.values())
        self._sessions.clear()
        for sess in sessions:
            await sess.stop_heartbeat()
            sess.agent.close()
