"""FastAPI application factory for the Sasori Lite / LangGraph runtime."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from sasori.core.ports import TelemetryPort, ToolPort
from sasori.runtime.brain_sessions import BrainSession, BrainSessionManager
from sasori.runtime.cluster import LangfuseTelemetryAdapter, RuntimeProfileConfig
from sasori.runtime.config import RuntimeConfig
from sasori.runtime.mcp_adapter import McpToolAdapter
from sasori.runtime.monitor import compute_monitor_inputs
from sasori.runtime.observability import (
    ACTIVE_BRAIN_SESSIONS,
    configure_json_logging,
    metrics_payload,
    record_tick_metric,
)
from sasori.runtime.sse import SseHub, SseTelemetryAdapter
from sasori.runtime.team_api import create_team_router
from sasori.sandbox.dev_sandbox import DevSandboxRunner, _offline_dev_planner
from sasori.sandbox.digital_habitat import _offline_habitat_planner
from sasori.sandbox.life_world import _offline_life_planner
from sasori.sandbox.mini_world import WorldMode, WorldSessionManager

if TYPE_CHECKING:
    from sasori.runtime.graph import LangGraphAgentRunner

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent.parent / "microscope" / "static"
RUNTIME_STATIC_DIR = Path(__file__).resolve().parent / "static"
_JSON_BODY = Body(default_factory=dict)
# The monitor loop runs slower than the actor: it holds the felt-state update
# (coherence + volition gate) on its own cadence instead of every actor tick.
_MONITOR_INTERVAL_S = 5.0
# The critic (reflection) is the slowest loop: LLM reflection only matters on
# real failure or episode end, so it sleeps much longer than the monitor.
_CRITIC_INTERVAL_S = 30.0


class _CompositeTelemetry:
    """Forwards telemetry events to multiple TelemetryPort sinks."""

    def __init__(self, *sinks: TelemetryPort) -> None:
        self._sinks = sinks

    def emit(self, event_type: str, payload: dict[str, object]) -> None:
        for sink in self._sinks:
            sink.emit(event_type, payload)


# One session exists from startup so the console opens straight into a live
# brain. More sessions (any persona) are created on demand via
# POST /api/brain/sessions with a session_id and persona.
SEED_SESSIONS: dict[str, str] = {
    "default": "pragmatic",
}


@dataclass
class _RuntimeState:
    target_dir: Path
    interactive: bool
    sse_hub: SseHub
    sse_adapter: SseTelemetryAdapter
    telemetry: TelemetryPort
    openrouter_active: bool = False
    dev_runner: DevSandboxRunner | None = None
    world_manager: WorldSessionManager | None = None
    brain_manager: BrainSessionManager | None = None
    graph_runner: LangGraphAgentRunner | None = None
    mcp_adapters: list[McpToolAdapter] = field(default_factory=list)
    dev_lock: asyncio.Lock | None = None
    dev_episode_seq: dict[str, int] = field(default_factory=dict)
    world_async_locks: dict[str, asyncio.Lock] = field(default_factory=dict)


def _require_dev(state: _RuntimeState) -> tuple[DevSandboxRunner, LangGraphAgentRunner, asyncio.Lock]:
    if not state.interactive or state.dev_runner is None or state.graph_runner is None:
        raise HTTPException(status_code=403, detail="Interactive mode is disabled")
    assert state.dev_lock is not None
    return state.dev_runner, state.graph_runner, state.dev_lock


def _require_brain(state: _RuntimeState) -> tuple[BrainSessionManager, LangGraphAgentRunner]:
    if not state.interactive or state.brain_manager is None or state.graph_runner is None:
        raise HTTPException(status_code=403, detail="Interactive mode is disabled")
    return state.brain_manager, state.graph_runner


def _parse_brain_mode(raw: object, *, default: str = "free_life") -> str:
    if raw is None or str(raw).strip() == "":
        return default
    mode = str(raw).strip().lower()
    if mode not in ("free_life", "life_sim", "habitat"):
        raise HTTPException(status_code=400, detail=f"Invalid brain mode: {raw!r}")
    return mode


def _get_brain_session(
    brain_manager: BrainSessionManager,
    session_id: str | None = None,
    tenant_id: str | None = None,
    mode: str = "free_life",
    persona: str = "pragmatic",
) -> BrainSession:
    try:
        session = brain_manager.get_or_create(
            session_id=session_id or "default",
            tenant_id=tenant_id or "default",
            mode=mode,
            persona=persona,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    ACTIVE_BRAIN_SESSIONS.set(len(brain_manager.list_sessions()))
    return session


def _parse_mcp_adapters_from_env() -> list[McpToolAdapter]:
    raw = os.environ.get("SASORI_MCP_COMMANDS", "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("Invalid SASORI_MCP_COMMANDS JSON; ignoring MCP adapters")
        return []
    if not isinstance(parsed, list):
        logger.warning("SASORI_MCP_COMMANDS must be a JSON list; ignoring MCP adapters")
        return []
    adapters: list[McpToolAdapter] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        command = str(item.get("command") or "").strip()
        if not command:
            continue
        raw_args = item.get("args")
        args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
        adapters.append(McpToolAdapter(command=command, args=args))
    return adapters


def _extract_brain_tick_mode(payload: dict[str, object]) -> str:
    step_data = payload.get("step")
    if isinstance(step_data, dict):
        mode = step_data.get("mode")
        if mode:
            return str(mode)
    return str(payload.get("status") or "awake")


def _require_world(state: _RuntimeState) -> WorldSessionManager:
    if not state.interactive or state.world_manager is None:
        raise HTTPException(status_code=403, detail="Interactive mode is disabled")
    return state.world_manager


def _parse_world_mode(raw: object) -> WorldMode | None:
    mode_raw = str(raw or "").strip().lower()
    if mode_raw in ("coop", "rivals", "mixed", "free_life"):
        return mode_raw  # type: ignore[return-value]
    return None


def _parse_agent_configs(raw: object) -> list[dict[str, str]] | None:
    if not isinstance(raw, list):
        return None
    return [dict(c) for c in raw if isinstance(c, dict)]


def _parse_int(raw: object, *, default: int, field_name: str) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}")
    try:
        return int(raw)  # type: ignore[arg-type]
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}") from exc


def _html_page(filename: str, *, base_dir: Path = STATIC_DIR) -> FileResponse:
    path = base_dir / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"Page not found: {filename}")
    return FileResponse(path, media_type="text/html; charset=utf-8")


async def _build_brain_state_unlocked(
    state: _RuntimeState,
    profile: str,
    session: BrainSession,
    graph_runner: LangGraphAgentRunner,
) -> dict[str, object]:
    """Build full brain state snapshot. Caller must hold session.lock."""
    snap = session.snapshot_unlocked()
    pinned_invariants: list[object] = []
    compacted_summary = ""
    thread_state = await graph_runner.get_thread_state(session.thread_id())
    if thread_state:
        raw_pinned = thread_state.get("pinned_invariants")
        if isinstance(raw_pinned, list):
            pinned_invariants = list(raw_pinned)
        compacted_summary = str(thread_state.get("compacted_summary") or "")

    snap["profile"] = profile
    snap["llm_enabled"] = state.openrouter_active
    snap["pinned_invariants"] = pinned_invariants
    snap["compacted_summary"] = compacted_summary
    snap["seq"] = session.seq
    snap["thread_id"] = session.thread_id()
    snap["gate"] = {
        "epoch": session.gate.epoch,
        "idle_state": session.gate.idle_state,
        "urge_slot": (
            {"origin": session.gate.urge_slot.origin, "text": session.gate.urge_slot.text}
            if session.gate.urge_slot is not None
            else None
        ),
    }
    snap["workers"] = [
        {
            "job_id": j.job_id,
            "goal": j.goal,
            "status": j.status,
            "ok": j.ok,
            "reply_expected": j.reply_expected,
        }
        for j in session.workers.active_jobs()
    ]
    snap["last_handoff"] = session.last_handoff
    pending_preview = (
        session.gate.format_inner(session.gate.pending_decisions)
        if session.gate.pending_decisions
        else None
    )
    snap["last_inner"] = pending_preview or session.last_inner
    snap["sessions_roster"] = session.session_statuses
    slices = session.responsibility.slices
    snap["slices"] = {
        "self": slices.self_slice,
        "rel": slices.rel_slice,
        "world": slices.world_slice,
        "revs": slices.revs,
    }
    return snap


async def _run_brain_tick(
    state: _RuntimeState,
    profile: str,
    session: BrainSession,
    graph_runner: LangGraphAgentRunner,
    *,
    force: bool = False,
) -> dict[str, object]:
    """Run one brain tick for a session without holding session.lock across LLM calls."""
    async with session.lock:
        soul_obj = getattr(session.agent, "soul", None)
        has_pending = bool(getattr(session.agent, "pending_user_message", ""))
        if (
            not force
            and not has_pending
            and soul_obj is not None
            and hasattr(soul_obj, "gate_decision")
            and soul_obj.gate_decision() == "sleep"
        ):
            brain_state = await _build_brain_state_unlocked(state, profile, session, graph_runner)
            return {"ok": True, "status": "sleep", **brain_state}

        session.gate.advance_epoch(new_user_turn=has_pending)
        worker_verdicts = session.workers.to_verdicts(current_epoch=session.gate.epoch)
        phase = "dialogue" if has_pending else "idle"
        for v in worker_verdicts:
            session.gate.admit(v, phase=phase)
        inner_text = session.gate.drain_inner() or ""
        if inner_text:
            session.last_inner = inner_text

        session.env.tick += 1
        thread_id = session.thread_id()
        pending_handoff = session.pending_handoff
        session.pending_handoff = ""
        user_text_snapshot = str(getattr(session.agent, "pending_user_message", "") or "")

    planner = (
        _offline_habitat_planner
        if session.mode == "habitat"
        else (_offline_life_planner if session.mode == "life_sim" else _offline_dev_planner)
    )
    res = await graph_runner.step(
        session.agent,
        session.env,
        thread_id=thread_id,
        fallback_planner=planner,
        workers=session.workers,
        inner_text=inner_text or "",
        handoff_text=pending_handoff,
    )
    # Deterministic verification trail: every step appends one line to the
    # session's chronicle.jsonl (append-only, never rewritten). The UI may
    # change shape; this file does not — it is the stable ground truth to
    # read with `tail -f` and to diff "was -> now".
    async with session.lock:
        soul_snap = session.agent.soul.snapshot() if hasattr(session.agent, "soul") else {}
        affect = soul_snap.get("affect", {}) if isinstance(soul_snap, dict) else {}
        session.agent.capsule.append_chronicle(
            "brain_tick",
            {
                "session_id": session.session_id,
                "persona": session.persona,
                "mode": session.mode,
                "tick": session.env.tick,
                "action": res.get("action", ""),
                "arg": str(res.get("arg", ""))[:200],
                "ok": bool(res.get("ok", False)),
                "mode_step": res.get("mode", ""),
                "say": str(res.get("say", ""))[:400],
                "thought": str(res.get("thought", ""))[:240],
                "result": str(res.get("result", ""))[:400],
                "affect": affect,
            },
        )
        session.record_life_step(res)
        session.history.append({"tick": session.env.tick, **res})
        session.history = session.history[-30:]
        resp_verdicts = session.responsibility.run_tick(
            session.agent,
            gate=session.gate,
            recent_user_text=user_text_snapshot,
            phase="dialogue" if user_text_snapshot else "idle",
        )
        session.session_statuses["master"] = {
            "role": "master",
            "status": "active",
            "detail": str(res.get("action") or "reply"),
        }
        revs = session.responsibility.slices.revs
        slices = session.responsibility.slices
        default_details = {
            "self": f"will={slices.self_slice.get('will_mode') or '—'} · voice={len(slices.self_slice.get('voice_exemplars') or [])}",
            "rel": f"quotes={len(slices.rel_slice.get('live_quotes') or [])}",
            "world": f"files={slices.world_slice.get('known_files', 0)}",
        }
        for v in resp_verdicts:
            session.session_statuses[v.origin] = {
                "role": "responsibility",
                "status": f"SPEAK({v.kind})" if v.speak else "SILENT",
                "rev": revs.get(v.origin, 0),
                "detail": v.text if v.speak else default_details.get(v.origin, ""),
            }
        session.last_error = ""
        brain_state = await _build_brain_state_unlocked(state, profile, session, graph_runner)
        return {"ok": True, "status": "awake", **brain_state, "step": res}


def _world_async_lock(state: _RuntimeState, session_id: str) -> asyncio.Lock:
    lock = state.world_async_locks.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        state.world_async_locks[session_id] = lock
    return lock


def create_fastapi_app(
    target_dir: Path,
    *,
    interactive: bool = True,
    use_openrouter: bool = True,
    checkpoint_db: Path | None = None,
) -> FastAPI:
    """Build and configure the FastAPI app for Sasori Lite."""
    configure_json_logging()
    profile_cfg = RuntimeProfileConfig.from_env()
    runtime_cfg = RuntimeConfig.from_env()
    sse_hub = SseHub()
    sse_adapter = SseTelemetryAdapter(sse_hub, default_channel="dev")
    telemetry: TelemetryPort = sse_adapter
    if (
        profile_cfg.profile == "cluster"
        and profile_cfg.langfuse_public_key
        and profile_cfg.langfuse_secret_key
    ):
        langfuse_adapter = LangfuseTelemetryAdapter(
            public_key=profile_cfg.langfuse_public_key,
            secret_key=profile_cfg.langfuse_secret_key,
            host=profile_cfg.langfuse_host,
        )
        if langfuse_adapter.enabled:
            telemetry = _CompositeTelemetry(sse_adapter, langfuse_adapter)

    state = _RuntimeState(
        target_dir=target_dir,
        interactive=interactive,
        sse_hub=sse_hub,
        sse_adapter=sse_adapter,
        telemetry=telemetry,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if state.interactive:
            from sasori.runtime.graph import LangGraphAgentRunner

            state.target_dir.mkdir(parents=True, exist_ok=True)
            openrouter_active = bool(
                use_openrouter and os.environ.get("OPENROUTER_API_KEY", "").strip()
            )
            state.openrouter_active = openrouter_active
            state.dev_lock = asyncio.Lock()
            state.dev_runner = DevSandboxRunner(
                state.target_dir / "dev_sandbox",
                use_openrouter=openrouter_active,
            )
            state.world_manager = WorldSessionManager(
                state.target_dir / "world",
                use_openrouter=openrouter_active,
            )
            state.brain_manager = BrainSessionManager(
                state.target_dir / "brain_sessions",
                openrouter_active=openrouter_active,
            )
            # Five hardcoded sessions exist from startup so the console and any
            # client can address them by id immediately, each with its persona.
            for _sid, _persona in SEED_SESSIONS.items():
                state.brain_manager.get_or_create(session_id=_sid, persona=_persona)
            for adapter in _parse_mcp_adapters_from_env():
                await adapter.open()
                state.mcp_adapters.append(adapter)
            tool_adapters: list[ToolPort] = list(state.mcp_adapters)
            state.graph_runner = LangGraphAgentRunner(
                checkpoint_db=checkpoint_db or (state.target_dir / "langgraph_checkpoints.sqlite"),
                openrouter_api_key=None if use_openrouter else "",
                telemetry=state.telemetry,
                postgres_dsn=(
                    profile_cfg.postgres_dsn if profile_cfg.profile == "cluster" else None
                ),
                mcp_adapters=tool_adapters,
            )
        try:
            yield
        finally:
            for adapter in state.mcp_adapters:
                try:
                    await adapter.aclose()
                except Exception:
                    logger.exception("Failed to close MCP adapter")
            if state.brain_manager is not None:
                await state.brain_manager.aclose()
            if state.graph_runner is not None:
                await state.graph_runner.aclose()
            if state.world_manager is not None:
                await asyncio.to_thread(state.world_manager.close_all)
            if state.dev_runner is not None:
                state.dev_runner.close()

    app = FastAPI(title="Sasori Runtime", lifespan=lifespan)

    if runtime_cfg.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(runtime_cfg.cors_origins),
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    def _verify_api_key(request: Request) -> None:
        expected = runtime_cfg.api_key
        if not expected:
            return
        auth_header = request.headers.get("authorization", "")
        x_api_key = request.headers.get("x-api-key", "")
        token = ""
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
        elif x_api_key:
            token = x_api_key.strip()
        if not token or not hmac.compare_digest(token, expected):
            raise HTTPException(status_code=401, detail="Invalid or missing API key")

    api_router = APIRouter(prefix="/api", dependencies=[Depends(_verify_api_key)])

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    if RUNTIME_STATIC_DIR.is_dir():
        app.mount(
            "/runtime-static",
            StaticFiles(directory=str(RUNTIME_STATIC_DIR)),
            name="runtime-static",
        )

    @app.get("/health")
    async def health() -> dict[str, object]:
        return {"status": "ok", "profile": profile_cfg.profile, "langgraph": True}

    @app.get("/metrics")
    async def metrics() -> Response:
        data, ctype = metrics_payload()
        return Response(content=data, media_type=ctype)

    @app.get("/")
    @app.get("/console")
    async def page_console() -> FileResponse:
        return _html_page("console.html", base_dir=RUNTIME_STATIC_DIR)

    @app.get("/team")
    async def page_team() -> FileResponse:
        return _html_page("team.html", base_dir=RUNTIME_STATIC_DIR)

    @app.get("/lab")
    async def page_lab() -> FileResponse:
        return _html_page("lab.html")

    @app.get("/world")
    async def page_world() -> FileResponse:
        return _html_page("world.html")

    @app.get("/dev")
    async def page_dev() -> FileResponse:
        return _html_page("dev.html")

    @api_router.get("/stream/{channel}")
    async def stream_channel(channel: str) -> StreamingResponse:
        return StreamingResponse(
            state.sse_hub.stream(channel),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @api_router.get("/brain/sessions")
    async def brain_sessions_list() -> dict[str, object]:
        brain_manager, _ = _require_brain(state)
        return {"sessions": brain_manager.list_sessions()}

    @api_router.post("/brain/sessions")
    async def brain_sessions_create(
        data: dict[str, object] = _JSON_BODY,
    ) -> dict[str, object]:
        brain_manager, graph_runner = _require_brain(state)
        sid = str(data.get("session_id") or "").strip() or "default"
        tid = str(data.get("tenant_id") or "").strip() or "default"
        mode = _parse_brain_mode(data.get("mode"), default="free_life")
        persona = str(data.get("persona") or "").strip() or "pragmatic"
        session = _get_brain_session(brain_manager, sid, tid, mode=mode, persona=persona)
        snap = await session.snapshot(
            graph_runner,
            profile=profile_cfg.profile,
            llm_enabled=state.openrouter_active,
        )
        return {
            "ok": True,
            **snap,
            "sessions": brain_manager.list_sessions(),
        }

    @api_router.get("/brain/state")
    async def brain_state(
        session_id: str = Query(default="default"),
    ) -> dict[str, object]:
        brain_manager, graph_runner = _require_brain(state)
        session = _get_brain_session(brain_manager, session_id)
        return await session.snapshot(
            graph_runner,
            profile=profile_cfg.profile,
            llm_enabled=state.openrouter_active,
        )

    @api_router.post("/brain/seed-repo")
    async def brain_seed_repo(data: dict[str, object] = _JSON_BODY) -> dict[str, object]:
        brain_manager, graph_runner = _require_brain(state)
        sid = str(data.get("session_id") or "").strip() or "default"
        session = _get_brain_session(brain_manager, sid)
        async with session.lock:
            copied = session.seed_repo()
            snap = await _build_brain_state_unlocked(
                state, profile_cfg.profile, session, graph_runner
            )
        return {"ok": True, "copied": copied, **snap}

    @api_router.post("/brain/perceive")
    async def brain_perceive(data: dict[str, object] = _JSON_BODY) -> dict[str, object]:
        brain_manager, graph_runner = _require_brain(state)
        sid = str(data.get("session_id") or "").strip() or "default"
        text = str(data.get("text") or "").strip()
        kind = str(data.get("kind") or "user").strip().lower()
        if not text:
            raise HTTPException(status_code=400, detail="Empty perception text")
        session = _get_brain_session(brain_manager, sid)
        started = time.perf_counter()
        ok = False
        mode = "unknown"
        try:
            async with session.step_lock:
                async with session.lock:
                    session.agent.pending_user_message = text
                    if kind == "event":
                        if hasattr(session.env, "last_event"):
                            session.env.last_event = text
                        elif hasattr(session.env, "dev_env"):
                            session.env.dev_env.last_event = text
                payload = await _run_brain_tick(
                    state, profile_cfg.profile, session, graph_runner, force=True
                )
                mode = _extract_brain_tick_mode(payload)
                ok = bool(payload.get("ok", True))
                state.sse_hub.publish("brain", "brain.tick", payload)
                return payload
        finally:
            record_tick_metric("brain", mode, ok, time.perf_counter() - started)

    @api_router.post("/brain/tick")
    async def brain_tick(data: dict[str, object] = _JSON_BODY) -> dict[str, object]:
        brain_manager, graph_runner = _require_brain(state)
        sid = str(data.get("session_id") or "").strip() or "default"
        force = bool(data.get("force", False))
        session = _get_brain_session(brain_manager, sid)
        started = time.perf_counter()
        ok = False
        mode = "unknown"
        try:
            async with session.step_lock:
                payload = await _run_brain_tick(
                    state, profile_cfg.profile, session, graph_runner, force=force
                )
                mode = _extract_brain_tick_mode(payload)
                ok = bool(payload.get("ok", True))
                state.sse_hub.publish("brain", "brain.tick", payload)
                return payload
        finally:
            record_tick_metric("brain", mode, ok, time.perf_counter() - started)

    @api_router.post("/brain/reset")
    async def brain_reset(data: dict[str, object] = _JSON_BODY) -> dict[str, object]:
        brain_manager, graph_runner = _require_brain(state)
        sid = str(data.get("session_id") or "").strip() or "default"
        mode = _parse_brain_mode(data.get("mode"), default="free_life")
        session = _get_brain_session(brain_manager, sid)
        await session.stop_heartbeat()
        await session.stop_workers()
        async with session.lock:
            session.reset(mode=mode)
            brain_snap = await _build_brain_state_unlocked(
                state, profile_cfg.profile, session, graph_runner
            )
            payload: dict[str, object] = {"ok": True, **brain_snap}
            state.sse_hub.publish("brain", "brain.reset", payload)
            return payload

    @api_router.post("/brain/rollover")
    async def brain_rollover(data: dict[str, object] = _JSON_BODY) -> dict[str, object]:
        brain_manager, graph_runner = _require_brain(state)
        sid = str(data.get("session_id") or "").strip() or "default"
        thought = str(data.get("thought") or "").strip()
        session = _get_brain_session(brain_manager, sid)
        async with session.step_lock:
            async with session.lock:
                tail = [
                    {
                        "role": "assistant" if item.get("say") else "step",
                        "content": str(item.get("say") or item.get("action") or ""),
                    }
                    for item in session.history[-4:]
                ]
                handoff = session.rollover(
                    gate=session.gate,
                    tail_messages=tail,
                    handoff_thought=thought,
                )
                session.agent.capsule.append_chronicle(
                    "brain_rollover",
                    {
                        "session_id": session.session_id,
                        "seq": session.seq,
                        "epoch": session.gate.epoch,
                        "thread_id": session.thread_id(),
                    },
                )
                brain_snap = await _build_brain_state_unlocked(
                    state, profile_cfg.profile, session, graph_runner
                )
                payload: dict[str, object] = {"ok": True, "handoff": handoff, **brain_snap}
                state.sse_hub.publish("brain", "brain.tick", payload)
                return payload

    @api_router.post("/brain/heartbeat")
    async def brain_heartbeat(data: dict[str, object] = _JSON_BODY) -> dict[str, object]:
        brain_manager, graph_runner = _require_brain(state)
        sid = str(data.get("session_id") or "").strip() or "default"
        action = str(data.get("action") or "").strip().lower()
        if action not in ("start", "pause"):
            raise HTTPException(status_code=400, detail="Invalid heartbeat action")
        raw_interval = data.get("interval_s", 4.0)
        if isinstance(raw_interval, bool):
            raise HTTPException(status_code=400, detail="Invalid interval_s")
        try:
            interval_s = max(0.5, min(60.0, float(raw_interval)))  # type: ignore[arg-type]
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail="Invalid interval_s") from exc

        session = _get_brain_session(brain_manager, sid)
        await session.stop_heartbeat()
        await session.stop_monitor()
        await session.stop_critic()
        if action == "start":

            async def _heartbeat_loop() -> None:
                while True:
                    await asyncio.sleep(interval_s)
                    try:
                        async with session.step_lock:
                            payload = await _run_brain_tick(
                                state, profile_cfg.profile, session, graph_runner
                            )
                        state.sse_hub.publish("brain", "brain.tick", payload)
                        umwelt_snap = payload.get("umwelt")
                        hibernating = isinstance(umwelt_snap, dict) and bool(
                            (umwelt_snap.get("will") or {}).get("hibernation_requested", False)
                        )
                        if payload.get("done") or hibernating:
                            session.heartbeat_task = None
                            state.sse_hub.publish(
                                "brain",
                                "brain.heartbeat",
                                {
                                    "session_id": session.session_id,
                                    "heartbeat_running": False,
                                    "hibernating": hibernating,
                                },
                            )
                            break
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.exception(
                            "Brain heartbeat tick failed for session %s",
                            session.session_id,
                        )
                        async with session.lock:
                            session.last_error = str(exc)
                        state.sse_hub.publish(
                            "brain",
                            "brain.error",
                            {
                                "session_id": session.session_id,
                                "error": str(exc),
                            },
                        )

            session.heartbeat_task = asyncio.create_task(_heartbeat_loop())

            async def _monitor_loop() -> None:
                while True:
                    await asyncio.sleep(_MONITOR_INTERVAL_S)
                    try:
                        async with session.lock:

                            def _tick() -> None:
                                inputs = compute_monitor_inputs(
                                    session.agent,
                                    session.env,
                                    api_key_present=bool(state.openrouter_active),
                                )
                                report = graph_runner.monitor.run_tick(
                                    session.agent, session.env, gate=session.gate, **inputs
                                )
                                session.session_statuses["monitor"] = {
                                    "role": "spectrum",
                                    "status": "SPEAK(risk)" if report.get("speak") else "SILENT",
                                    "detail": f"coherence={float(report.get('coherence', 1.0)):.2f}",
                                }

                            await asyncio.to_thread(_tick)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.exception(
                            "Monitor loop failed for session %s",
                            session.session_id,
                        )
                        async with session.lock:
                            session.last_error = str(exc)

            session.monitor_task = asyncio.create_task(_monitor_loop())

            async def _critic_loop() -> None:
                while True:
                    await asyncio.sleep(_CRITIC_INTERVAL_S)
                    try:
                        async with session.lock:
                            reflected = await asyncio.to_thread(
                                graph_runner.critic.run_tick,
                                session.agent,
                                session.env,
                                gate=session.gate,
                            )
                            session.session_statuses["critic"] = {
                                "role": "spectrum",
                                "status": "SPEAK" if reflected else "SILENT",
                                "detail": "reflected" if reflected else "calm",
                            }
                        if reflected:
                            logger.info(
                                "Critic reflected for session %s",
                                session.session_id,
                            )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.exception(
                            "Critic loop failed for session %s",
                            session.session_id,
                        )
                        async with session.lock:
                            session.last_error = str(exc)

            session.critic_task = asyncio.create_task(_critic_loop())

        async with session.lock:
            brain_snap = await _build_brain_state_unlocked(
                state, profile_cfg.profile, session, graph_runner
            )
            payload: dict[str, object] = {"ok": True, **brain_snap}
            state.sse_hub.publish("brain", "brain.heartbeat", payload)
            return payload

    @api_router.get("/dev/state")
    async def dev_state() -> dict[str, object]:
        dev_runner, _, dev_lock = _require_dev(state)
        async with dev_lock:
            snap = dev_runner.snapshot()
            snap["llm_enabled"] = state.openrouter_active
            return snap

    @api_router.post("/dev/step")
    async def dev_step() -> dict[str, object]:
        dev_runner, graph_runner, dev_lock = _require_dev(state)
        started = time.perf_counter()
        ok = False
        mode = "unknown"
        try:
            async with dev_lock:
                if dev_runner.env.is_done():
                    if not dev_runner.reflected:
                        dev_runner.reflected = True
                        dev_runner.agent.reflect_episode(dev_runner.env)
                    snap = dev_runner.snapshot()
                    snap["llm_enabled"] = state.openrouter_active
                    payload: dict[str, object] = {
                        "ok": True,
                        "tick": dev_runner.env.tick,
                        "done": True,
                        **snap,
                    }
                    mode = "done"
                    ok = True
                    state.sse_hub.publish("dev", "dev.step", payload)
                    return payload

                dev_runner.env.tick += 1
                scenario_id = dev_runner.env.scenario_id
                seq = state.dev_episode_seq.get(scenario_id, 0)
                res = await graph_runner.step(
                    dev_runner.agent,
                    dev_runner.env,
                    thread_id=f"dev:{scenario_id}:{seq}",
                    fallback_planner=_offline_dev_planner,
                )
                dev_runner.history.append({"tick": dev_runner.env.tick, **res})
                dev_runner.history = dev_runner.history[-30:]

                if res.get("done") or dev_runner.env.is_done():
                    dev_runner.reflected = True

                snap = dev_runner.snapshot()
                snap["llm_enabled"] = state.openrouter_active
                payload = {
                    "ok": True,
                    "tick": dev_runner.env.tick,
                    **res,
                    "done": dev_runner.env.is_done(),
                    **snap,
                }
                mode = str(res.get("mode") or "unknown")
                ok = bool(payload.get("ok", True))
                state.sse_hub.publish("dev", "dev.step", payload)
                return payload
        finally:
            record_tick_metric("dev", mode, ok, time.perf_counter() - started)

    @api_router.post("/dev/reset")
    async def dev_reset(data: dict[str, object] = _JSON_BODY) -> dict[str, object]:
        dev_runner, _, dev_lock = _require_dev(state)
        scenario_id = str(data.get("scenario_id") or "").strip() or None
        async with dev_lock:
            snap = dev_runner.reset(scenario_id=scenario_id)
            active_scenario = dev_runner.env.scenario_id
            state.dev_episode_seq[active_scenario] = (
                state.dev_episode_seq.get(active_scenario, 0) + 1
            )
            snap["llm_enabled"] = state.openrouter_active
        payload: dict[str, object] = {"ok": True, **snap}
        state.sse_hub.publish("dev", "dev.reset", payload)
        return payload

    @api_router.post("/dev/transfer")
    async def dev_transfer() -> dict[str, object]:
        dev_runner, _, dev_lock = _require_dev(state)
        async with dev_lock:
            imported = dev_runner.import_universal_playbook(state.target_dir / "world")
            snap = dev_runner.snapshot()
            snap["llm_enabled"] = state.openrouter_active
        payload: dict[str, object] = {"ok": True, "imported": imported, **snap}
        state.sse_hub.publish("dev", "dev.transfer", payload)
        return payload

    @api_router.get("/world/sessions")
    async def world_sessions_list() -> dict[str, object]:
        world_manager = _require_world(state)
        sessions = await asyncio.to_thread(world_manager.list_sessions)
        return {
            "sessions": sessions,
            "active_session_id": world_manager.active_session_id,
        }

    @api_router.post("/world/sessions")
    async def world_sessions_create(
        data: dict[str, object] = _JSON_BODY,
    ) -> dict[str, object]:
        world_manager = _require_world(state)
        name = str(data.get("name") or "").strip() or None
        mode_val: WorldMode = _parse_world_mode(data.get("mode")) or "free_life"
        num_agents = _parse_int(data.get("num_agents", 2), default=2, field_name="num_agents")
        if num_agents < 1 or num_agents > runtime_cfg.max_agents_per_session:
            raise HTTPException(
                status_code=400,
                detail=f"num_agents must be between 1 and {runtime_cfg.max_agents_per_session}",
            )
        fog_of_war = bool(data.get("fog_of_war", True))
        main_goal = str(data.get("main_goal") or "").strip() or None
        agent_configs = _parse_agent_configs(data.get("agent_configs"))
        auto_start = bool(data.get("auto_start", False))
        view_as = str(data.get("view_as") or "all").strip()
        sess = await asyncio.to_thread(
            world_manager.create_session,
            name=name,
            mode=mode_val,
            num_agents=num_agents,
            fog_of_war=fog_of_war,
            main_goal=main_goal,
            agent_configs=agent_configs,
            auto_start=auto_start,
        )
        snap = await asyncio.to_thread(sess.snapshot, view_as=view_as)
        snap["sessions"] = await asyncio.to_thread(world_manager.list_sessions)
        payload: dict[str, object] = {"ok": True, **snap}
        state.sse_hub.publish("world", "world.session_created", payload)
        return payload

    @api_router.post("/world/sessions/start")
    async def world_sessions_start(
        data: dict[str, object] = _JSON_BODY,
    ) -> dict[str, object]:
        world_manager = _require_world(state)
        sid = str(data.get("session_id") or "").strip() or None
        view_as = str(data.get("view_as") or "all").strip()
        sess = world_manager.get(sid)
        await asyncio.to_thread(sess.start)
        snap = await asyncio.to_thread(sess.snapshot, view_as=view_as)
        snap["sessions"] = await asyncio.to_thread(world_manager.list_sessions)
        return {"ok": True, **snap}

    @api_router.post("/world/sessions/pause")
    async def world_sessions_pause(
        data: dict[str, object] = _JSON_BODY,
    ) -> dict[str, object]:
        world_manager = _require_world(state)
        sid = str(data.get("session_id") or "").strip() or None
        view_as = str(data.get("view_as") or "all").strip()
        sess = world_manager.get(sid)
        await asyncio.to_thread(sess.pause)
        snap = await asyncio.to_thread(sess.snapshot, view_as=view_as)
        snap["sessions"] = await asyncio.to_thread(world_manager.list_sessions)
        return {"ok": True, **snap}

    @api_router.post("/world/sessions/delete")
    async def world_sessions_delete(
        data: dict[str, object] = _JSON_BODY,
    ) -> dict[str, object]:
        world_manager = _require_world(state)
        sid = str(data.get("session_id") or "").strip()
        deleted = await asyncio.to_thread(world_manager.delete_session, sid)
        if deleted:
            state.world_async_locks.pop(sid, None)
        sess = world_manager.get()
        snap = await asyncio.to_thread(sess.snapshot)
        snap["sessions"] = await asyncio.to_thread(world_manager.list_sessions)
        return {"ok": deleted, **snap}

    @api_router.get("/world/state")
    async def world_state(
        view_as: str = Query(default="all"),
        session_id: str | None = Query(default=None),
    ) -> dict[str, object]:
        world_manager = _require_world(state)
        sess = world_manager.get(session_id)
        snap = await asyncio.to_thread(sess.snapshot, view_as=view_as)
        snap["sessions"] = await asyncio.to_thread(world_manager.list_sessions)
        return snap

    @api_router.post("/world/step")
    async def world_step(data: dict[str, object] = _JSON_BODY) -> dict[str, object]:
        world_manager = _require_world(state)
        sid = str(data.get("session_id") or "").strip() or None
        view_as = str(data.get("view_as") or "all").strip()
        sess = world_manager.get(sid)
        res = await asyncio.to_thread(sess.step_once)
        snap = await asyncio.to_thread(sess.snapshot, view_as=view_as)
        snap["sessions"] = await asyncio.to_thread(world_manager.list_sessions)
        payload: dict[str, object] = {"ok": True, **res, **snap}
        state.sse_hub.publish("world", "world.step", payload)
        return payload

    @api_router.post("/world/event")
    async def world_event(data: dict[str, object] = _JSON_BODY) -> dict[str, object]:
        world_manager = _require_world(state)
        sid = str(data.get("session_id") or "").strip() or None
        kind = str(data.get("kind") or "").strip()
        view_as = str(data.get("view_as") or "all").strip()
        if not kind:
            raise HTTPException(status_code=400, detail="Missing event kind")
        sess = world_manager.get(sid)

        def _inject_event() -> str:
            with sess.lock:
                return sess.runner.world.inject_event(kind)

        msg = await asyncio.to_thread(_inject_event)
        snap = await asyncio.to_thread(sess.snapshot, view_as=view_as)
        snap["sessions"] = await asyncio.to_thread(world_manager.list_sessions)
        payload: dict[str, object] = {"ok": True, "message": msg, **snap}
        state.sse_hub.publish("world", "world.event", payload)
        return payload

    @api_router.post("/world/reset")
    async def world_reset(data: dict[str, object] = _JSON_BODY) -> dict[str, object]:
        world_manager = _require_world(state)
        sid = str(data.get("session_id") or "").strip() or None
        main_goal = str(data.get("main_goal") or "").strip() or None
        mode_val_opt = _parse_world_mode(data.get("mode"))
        num_raw = data.get("num_agents")
        num_agents = (
            _parse_int(num_raw, default=2, field_name="num_agents")
            if num_raw is not None
            else None
        )
        if num_agents is not None and (
            num_agents < 1 or num_agents > runtime_cfg.max_agents_per_session
        ):
            raise HTTPException(
                status_code=400,
                detail=f"num_agents must be between 1 and {runtime_cfg.max_agents_per_session}",
            )
        fog_raw = data.get("fog_of_war")
        fog_of_war = bool(fog_raw) if isinstance(fog_raw, bool) else None
        agent_configs = _parse_agent_configs(data.get("agent_configs"))
        view_as = str(data.get("view_as") or "all").strip()
        sess = world_manager.get(sid)
        await asyncio.to_thread(
            sess.reset,
            main_goal=main_goal,
            mode=mode_val_opt,
            num_agents=num_agents,
            fog_of_war=fog_of_war,
            agent_configs=agent_configs,
        )
        snap = await asyncio.to_thread(sess.snapshot, view_as=view_as)
        snap["sessions"] = await asyncio.to_thread(world_manager.list_sessions)
        payload: dict[str, object] = {"ok": True, **snap}
        state.sse_hub.publish("world", "world.reset", payload)
        return payload

    @api_router.post("/world/train")
    async def world_train(data: dict[str, object] = _JSON_BODY) -> dict[str, object]:
        world_manager = _require_world(state)
        sid = str(data.get("session_id") or "").strip() or None
        episodes = _parse_int(data.get("episodes", 3), default=3, field_name="episodes")
        if episodes < 1 or episodes > runtime_cfg.max_train_episodes:
            raise HTTPException(
                status_code=400,
                detail=f"episodes must be between 1 and {runtime_cfg.max_train_episodes}",
            )
        view_as = str(data.get("view_as") or "all").strip()
        sess = world_manager.get(sid)
        await asyncio.to_thread(sess.pause)
        async with _world_async_lock(state, sess.session_id):
            await sess.runner.auto_train(episodes=episodes)
        snap = await asyncio.to_thread(sess.snapshot, view_as=view_as)
        snap["sessions"] = await asyncio.to_thread(world_manager.list_sessions)
        payload: dict[str, object] = {"ok": True, **snap}
        state.sse_hub.publish("world", "world.train", payload)
        return payload

    @api_router.post("/world/chat")
    async def world_chat(data: dict[str, object] = _JSON_BODY) -> dict[str, object]:
        world_manager = _require_world(state)
        sid = str(data.get("session_id") or "").strip() or None
        text = str(data.get("text") or "").strip()
        view_as = str(data.get("view_as") or "all").strip()
        if not text:
            raise HTTPException(status_code=400, detail="Empty message")
        sess = world_manager.get(sid)
        async with _world_async_lock(state, sess.session_id):
            await sess.runner.post_user_chat(text)
        snap = await asyncio.to_thread(sess.snapshot, view_as=view_as)
        snap["sessions"] = await asyncio.to_thread(world_manager.list_sessions)
        payload: dict[str, object] = {"ok": True, **snap}
        state.sse_hub.publish("world", "world.chat", payload)
        return payload

    app.include_router(api_router)
    app.include_router(create_team_router(target_dir))
    return app
