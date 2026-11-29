"""Stdlib HTTP server: Technical Playground, Sandbox Time-Warp, & Microscope for Sasori."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
import urllib.parse
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from sasori.core.attention import (
    CRITICAL_URGENCY,
    FADE_HALF_LIFE_S,
    HABIT_WEIGHTS,
    HELD_AT_MOST,
    MAX_TACT_THRESHOLD,
    MIN_TACT_THRESHOLD,
)
from sasori.core.llm_openrouter import (
    OpenRouterClient,
    OpenRouterFastBrain,
    OpenRouterSlowBrain,
)
from sasori.core.loop import FastBrain, PerceivedInput, SasoriCore, SlowBrain
from sasori.core.state import BudgetTracker, InstanceCapsule, Intent, atomic_write_json
from sasori.sandbox.dev_sandbox import DevSandboxRunner
from sasori.sandbox.mini_world import WorldMode, WorldSessionManager
from sasori.sandbox.tester_agent import AITesterAgent
from sasori.supervisor.supervisor import run_puppet_subprocess

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_ALLOWLIST: dict[str, str] = {
    "arena.css": "text/css; charset=utf-8",
    "arena.js": "application/javascript; charset=utf-8",
    "styles.css": "text/css; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "world.css": "text/css; charset=utf-8",
    "world.js": "application/javascript; charset=utf-8",
    "dev.js": "application/javascript; charset=utf-8",
}


def _read_json(path: Path, default: object) -> object:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def _resolve_dirs(target_dir: Path) -> tuple[Path, Path]:
    if (target_dir / "instance").is_dir():
        return target_dir / "instance", target_dir
    return target_dir, target_dir


def build_snapshot(target_dir: Path) -> dict[str, object]:
    """Collect a strictly read-only snapshot of an instance or sandbox run."""
    instance_dir, run_dir = _resolve_dirs(target_dir)
    db_path = instance_dir / "memory.sqlite"

    db_counts: dict[str, int] = {"episodes": 0, "active_facts": 0, "lessons": 0}
    active_facts: dict[str, str] = {}
    fact_history: list[dict[str, object]] = []
    lessons: list[dict[str, str]] = []
    episodes: list[dict[str, object]] = []

    if db_path.exists():
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA busy_timeout=2000")
            db_counts["episodes"] = int(conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0])
            db_counts["active_facts"] = int(
                conn.execute("SELECT COUNT(*) FROM facts WHERE valid_to IS NULL").fetchone()[0]
            )
            db_counts["lessons"] = int(conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0])
            for pred, val in conn.execute(
                "SELECT predicate, value FROM facts WHERE valid_to IS NULL ORDER BY valid_from ASC"
            ).fetchall():
                active_facts[str(pred)] = str(val)
            for fid, pred, val, v_from, v_to, sup, src_ep in conn.execute(
                """
                SELECT f.id, f.predicate, f.value, f.valid_from, f.valid_to, f.supersedes,
                       MIN(fs.episode_id) AS source_episode_id
                FROM facts f
                LEFT JOIN fact_sources fs ON fs.fact_id = f.id
                GROUP BY f.id
                ORDER BY f.id DESC LIMIT 100
                """
            ).fetchall():
                fact_history.append(
                    {
                        "id": int(fid),
                        "predicate": str(pred),
                        "value": str(val),
                        "valid_from": float(v_from),
                        "valid_to": float(v_to) if v_to is not None else None,
                        "supersedes": int(sup) if sup is not None else None,
                        "source_episode_id": str(src_ep) if src_ep is not None else None,
                    }
                )
            for fcls, ltxt in conn.execute(
                "SELECT fault_class, lesson_text FROM lessons ORDER BY id DESC LIMIT 20"
            ).fetchall():
                lessons.append({"fault_class": str(fcls), "lesson_text": str(ltxt)})
            for eid, txt, person, addressed, trusted, created_at in conn.execute(
                """
                SELECT id, text, person, addressed, trusted, created_at
                FROM episodes ORDER BY created_at DESC, rowid DESC LIMIT 60
                """
            ).fetchall():
                episodes.append(
                    {
                        "id": str(eid),
                        "text": str(txt),
                        "person": bool(person),
                        "addressed": bool(addressed),
                        "trusted": bool(trusted),
                        "created_at": float(created_at),
                    }
                )
            episodes.reverse()
        finally:
            conn.close()

    chronicle_path = instance_dir / "chronicle.jsonl"
    chronicle: list[dict[str, object]] = []
    if chronicle_path.exists():
        lines = chronicle_path.read_text(encoding="utf-8", errors="replace").splitlines()[-80:]
        for line in lines:
            if line.strip():
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, dict):
                        chronicle.append(parsed)
                except json.JSONDecodeError:
                    continue

    puppets_dir = instance_dir / "puppets"
    puppets: list[str] = []
    puppet_code: dict[str, str] = {}
    if puppets_dir.is_dir():
        for p in sorted(puppets_dir.iterdir()):
            if p.is_file():
                puppets.append(p.name)
                puppet_code[p.name] = p.read_text(encoding="utf-8", errors="replace")[:8192]

    intents_raw = _read_json(instance_dir / "intents.json", {"intents": []})
    intents = intents_raw.get("intents", []) if isinstance(intents_raw, dict) else []

    return {
        "instance_dir": str(instance_dir),
        "identity": _read_json(instance_dir / "identity.json", {}),
        "db_counts": db_counts,
        "active_facts": active_facts,
        "fact_history": fact_history,
        "lessons": lessons,
        "episodes": episodes,
        "budget": _read_json(instance_dir / "budget.json", {}),
        "intents": intents,
        "puppets": puppets,
        "puppet_code": puppet_code,
        "chronicle": chronicle,
        "scorecard": _read_json(run_dir / "scorecard.json", {}),
        "qa_report": _read_json(run_dir / "qa_report.json", {}),
    }


def _advance_active_goal(
    core: SasoriCore, sim_state: dict[str, float]
) -> tuple[dict[str, object] | None, str, int]:
    """Execute one real planned step on the highest-priority active or waiting intent."""
    step = asyncio.run(
        core.step_intent(
            now=sim_state["virtual_now"],
            puppet_runner=lambda path, pl: run_puppet_subprocess(path, pl, timeout_s=3.0),
        )
    )
    if step is None:
        return None, "Idle tick — no active intents.", 0
    return step, str(step.get("note") or f"Step executed: {step.get('action')}"), 1


def _run_sim_day_step(core: SasoriCore, target_dir: Path, sim_state: dict[str, float]) -> tuple[int, int, int]:
    sim_state["day"] = sim_state["day"] + 1.0
    day_num = int(sim_state["day"])
    t_base = sim_state["virtual_now"]
    sim_state["virtual_now"] = t_base + 24 * 3600.0
    sim_state["hour"] = 9.0

    day_events = [
        PerceivedInput(
            episode_id=f"vday-{day_num}-am",
            text=f"Virtual day {day_num}: working in deep focus on code.",
            person=True,
            addressed=False,
            user_focused=True,
            created_at=t_base + 9 * 3600.0,
        ),
        PerceivedInput(
            episode_id=f"vday-{day_num}-pm",
            text=f"Virtual day {day_num}: check system health and active goals.",
            person=True,
            addressed=False,
            user_focused=True,
            created_at=t_base + 16 * 3600.0,
        ),
    ]
    for ev in day_events:
        asyncio.run(core.handle_perceived(ev))

    _, _, goals_done = _advance_active_goal(core, sim_state)
    dream_eps = [(ev.episode_id, ev.text, float(ev.created_at or 0.0)) for ev in day_events]
    facts_upserted = asyncio.run(core.run_dream_cycle(dream_eps))
    core.attention.verbalize(now=t_base + 24 * 3600.0)
    core.run_meta_reflection()
    core.capsule.append_chronicle(
        "sim_day",
        {"day": day_num, "episodes_added": len(day_events), "facts_upserted": facts_upserted},
    )
    return len(day_events), facts_upserted, goals_done


class MicroscopeServer(ThreadingHTTPServer):
    """HTTP server holding an optional interactive SasoriCore reference."""

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        *,
        core: SasoriCore | None = None,
        extra_cores: list[SasoriCore] | None = None,
        world_manager: WorldSessionManager | None = None,
        dev_runner: DevSandboxRunner | None = None,
    ) -> None:
        self.sasori_core = core
        self.extra_cores: list[SasoriCore] = extra_cores if extra_cores is not None else []
        self.world_manager = world_manager
        self.dev_runner = dev_runner
        super().__init__(server_address, handler_cls)

    def server_close(self) -> None:
        if self.dev_runner is not None:
            self.dev_runner.close()
            self.dev_runner = None
        if self.world_manager is not None:
            self.world_manager.close_all()
            self.world_manager = None
        if self.sasori_core is not None:
            self.sasori_core.close()
            self.sasori_core = None
        for extra in self.extra_cores:
            extra.close()
        self.extra_cores.clear()
        super().server_close()


def create_microscope_server(
    target_dir: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8790,
    interactive: bool = False,
    use_openrouter: bool = False,
) -> MicroscopeServer:
    """Create HTTP Arena/Playground/Microscope server."""
    instance_dir, _ = _resolve_dirs(target_dir)
    core: SasoriCore | None = None
    world_manager: WorldSessionManager | None = None
    dev_runner: DevSandboxRunner | None = None
    openrouter_client: OpenRouterClient | None = None
    raw_client: OpenRouterClient | None = None
    openrouter_active = False
    core_lock = threading.Lock()
    sim_state: dict[str, float] = {"day": 1.0, "hour": 9.0, "virtual_now": time.time()}
    extra_cores: list[SasoriCore] = []
    arena_state: dict[str, object] = {
        "raw_stateless_calls": 0,
        "raw_stateless_cost": 0.0,
        "raw_history_calls": 0,
        "raw_history_cost": 0.0,
        "raw_history_messages": [],
        "sasori_core_calls": 0,
        "sasori_quiet_calls": 0,
    }

    if interactive:
        capsule = InstanceCapsule(instance_dir)
        fast_brain: FastBrain | None = None
        slow_brain: SlowBrain | None = None
        if use_openrouter and os.environ.get("OPENROUTER_API_KEY", "").strip():
            openrouter_client = OpenRouterClient()
            raw_client = OpenRouterClient()
            fast_brain = OpenRouterFastBrain(openrouter_client)
            slow_brain = OpenRouterSlowBrain(openrouter_client)
            openrouter_active = True
        core = SasoriCore(capsule, fast_brain=fast_brain, slow_brain=slow_brain)
        world_manager = WorldSessionManager(
            instance_dir.parent / "world", use_openrouter=openrouter_active
        )
        dev_runner = DevSandboxRunner(
            instance_dir.parent / "dev_sandbox", use_openrouter=openrouter_active
        )

    def _get_quiet_core() -> SasoriCore | None:
        if not interactive:
            return None
        if extra_cores:
            return extra_cores[0]
        quiet_dir = instance_dir.parent / "instance_quiet"
        q_capsule = InstanceCapsule(quiet_dir)
        ident = q_capsule.load_identity()
        ident["base_tact_threshold"] = 0.75
        q_capsule.save_identity(ident)
        q_fast: FastBrain | None = (
            OpenRouterFastBrain(openrouter_client) if openrouter_client is not None else None
        )
        q_slow: SlowBrain | None = (
            OpenRouterSlowBrain(openrouter_client) if openrouter_client is not None else None
        )
        q_core = SasoriCore(q_capsule, fast_brain=q_fast, slow_brain=q_slow)
        extra_cores.append(q_core)
        return q_core

    def _compare_stats() -> dict[str, object]:
        q_core = extra_cores[0] if extra_cores else None
        return {
            "raw_stateless": {
                "calls": arena_state["raw_stateless_calls"],
                "cost_usd": round(float(arena_state["raw_stateless_cost"]), 6),  # type: ignore[arg-type]
            },
            "raw_history": {
                "calls": arena_state["raw_history_calls"],
                "cost_usd": round(float(arena_state["raw_history_cost"]), 6),  # type: ignore[arg-type]
            },
            "sasori_core": {
                "calls": arena_state["sasori_core_calls"],
                "cost_usd": round(core.budget.spent_total_usd, 6) if core else 0.0,
                "active_facts": core.memory.active_facts() if core else {},
            },
            "sasori_quiet": {
                "calls": arena_state["sasori_quiet_calls"],
                "cost_usd": round(q_core.budget.spent_total_usd, 6) if q_core else 0.0,
                "active_facts": q_core.memory.active_facts() if q_core else {},
            },
        }

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, payload: dict[str, object], status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path.startswith("/api/snapshot"):
                snap = build_snapshot(target_dir)
                snap["interactive"] = interactive
                snap["openrouter"] = openrouter_active
                snap["virtual_day"] = int(sim_state["day"])
                snap["virtual_hour"] = int(sim_state["hour"])

                if core is not None:
                    with core_lock:
                        verbalized = core.attention.verbalize(now=sim_state["virtual_now"])
                        client_obj = getattr(core.fast_brain, "client", None)
                        snap["attention_note"] = verbalized
                        snap["runtime"] = {
                            "fast_brain_class": type(core.fast_brain).__name__,
                            "slow_brain_class": type(core.slow_brain).__name__,
                            "model": (
                                str(getattr(client_obj, "model", "rule-based"))
                                if client_obj is not None
                                else "rule-based"
                            ),
                            "openrouter_calls": (
                                int(getattr(client_obj, "call_count", 0))
                                if client_obj is not None
                                else 0
                            ),
                            "openrouter_cost_usd": (
                                float(getattr(client_obj, "total_cost_usd", 0.0))
                                if client_obj is not None
                                else 0.0
                            ),
                            "virtual_now": sim_state["virtual_now"],
                            "fault_counts": dict(core._fault_counts),
                        }
                        snap["attention"] = {
                            "base_tact": core.attention.base_tact,
                            "unanswered_outreaches": core.attention.unanswered_outreaches,
                            "last_user_speech_at": core.attention.last_user_speech_at,
                            "verbalized": verbalized,
                            "constants": {
                                "CRITICAL_URGENCY": CRITICAL_URGENCY,
                                "FADE_HALF_LIFE_S": FADE_HALF_LIFE_S,
                                "HELD_AT_MOST": HELD_AT_MOST,
                                "HABIT_WEIGHTS": list(HABIT_WEIGHTS),
                                "MIN_TACT_THRESHOLD": MIN_TACT_THRESHOLD,
                                "MAX_TACT_THRESHOLD": MAX_TACT_THRESHOLD,
                            },
                            "thresholds": {
                                "normal": core.attention.tact_threshold(),
                                "focused": core.attention.tact_threshold(user_focused=True),
                                "frustrated": core.attention.tact_threshold(user_frustrated=True),
                                "quiet_hours": core.attention.tact_threshold(quiet_hours=True),
                                "all_flags": core.attention.tact_threshold(
                                    user_focused=True,
                                    user_frustrated=True,
                                    quiet_hours=True,
                                ),
                            },
                            "items": [
                                {
                                    "key": it.key,
                                    "summary": it.summary,
                                    "care": round(it.care, 4),
                                    "pressing": round(it.pressing, 4),
                                    "said_count": it.said_count,
                                    "habit_factor": it.habit_factor,
                                    "effective_urgency": round(it.effective_urgency, 4),
                                    "carried": it.carried,
                                    "updated_at": it.updated_at,
                                }
                                for it in core.attention.items.values()
                            ],
                        }
                        snap["budget_remaining"] = {
                            "fast": core.budget.remaining("fast"),
                            "slow": core.budget.remaining("slow"),
                            "motor": core.budget.remaining("motor"),
                            "total": round(
                                max(0.0, core.budget.total_cap_usd - core.budget.spent_total_usd),
                                6,
                            ),
                        }
                else:
                    identity = snap.get("identity")
                    base_tact_val = (
                        float(identity.get("base_tact_threshold", 0.45))
                        if isinstance(identity, dict)
                        else 0.45
                    )
                    base_tact_val = round(
                        min(MAX_TACT_THRESHOLD, max(MIN_TACT_THRESHOLD, base_tact_val)), 4
                    )
                    snap["attention_note"] = "Read-only inspection mode."
                    snap["runtime"] = {
                        "fast_brain_class": "ReadOnly",
                        "slow_brain_class": "ReadOnly",
                        "model": "read-only",
                        "openrouter_calls": 0,
                        "openrouter_cost_usd": 0.0,
                        "virtual_now": sim_state["virtual_now"],
                        "fault_counts": {},
                    }
                    snap["attention"] = {
                        "base_tact": base_tact_val,
                        "unanswered_outreaches": 0,
                        "last_user_speech_at": 0.0,
                        "verbalized": "Read-only inspection mode.",
                        "constants": {
                            "CRITICAL_URGENCY": CRITICAL_URGENCY,
                            "FADE_HALF_LIFE_S": FADE_HALF_LIFE_S,
                            "HELD_AT_MOST": HELD_AT_MOST,
                            "HABIT_WEIGHTS": list(HABIT_WEIGHTS),
                            "MIN_TACT_THRESHOLD": MIN_TACT_THRESHOLD,
                            "MAX_TACT_THRESHOLD": MAX_TACT_THRESHOLD,
                        },
                        "thresholds": {
                            "normal": base_tact_val,
                            "focused": min(MAX_TACT_THRESHOLD, round(base_tact_val + 0.30, 4)),
                            "frustrated": min(MAX_TACT_THRESHOLD, round(base_tact_val + 0.25, 4)),
                            "quiet_hours": min(MAX_TACT_THRESHOLD, round(base_tact_val + 0.30, 4)),
                            "all_flags": MAX_TACT_THRESHOLD,
                        },
                        "items": [],
                    }
                    b_dict = snap.get("budget")
                    tracker = (
                        BudgetTracker.from_dict(b_dict)
                        if isinstance(b_dict, dict) and b_dict
                        else BudgetTracker()
                    )
                    snap["budget_remaining"] = {
                        "fast": tracker.remaining("fast"),
                        "slow": tracker.remaining("slow"),
                        "motor": tracker.remaining("motor"),
                        "total": round(
                            max(0.0, tracker.total_cap_usd - tracker.spent_total_usd), 6
                        ),
                    }
                self._send_json(snap)
                return

            if self.path == "/api/compare/state":
                with core_lock:
                    model_name = (
                        openrouter_client.model if openrouter_client is not None else "rule-based"
                    )
                    payload: dict[str, object] = {
                        "openrouter": openrouter_active,
                        "model": model_name,
                        "stats": _compare_stats(),
                    }
                self._send_json(payload)
                return

            if self.path == "/" or self.path.startswith("/?"):
                arena_path = STATIC_DIR / "arena.html"
                body = arena_path.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/lab" or self.path.startswith("/lab?"):
                lab_path = STATIC_DIR / "lab.html"
                body = lab_path.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/world" or self.path.startswith("/world?"):
                world_path = STATIC_DIR / "world.html"
                body = world_path.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/dev" or self.path.startswith("/dev?"):
                dev_path = STATIC_DIR / "dev.html"
                body = dev_path.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/api/dev/state":
                if dev_runner is None:
                    self._send_json(
                        {"error": "Interactive mode is disabled"}, HTTPStatus.FORBIDDEN
                    )
                    return
                with core_lock:
                    snap = dev_runner.snapshot()
                self._send_json(snap)
                return

            if self.path == "/api/world/sessions":
                if world_manager is None:
                    self._send_json(
                        {"error": "Interactive mode is disabled"}, HTTPStatus.FORBIDDEN
                    )
                    return
                self._send_json(
                    {
                        "sessions": world_manager.list_sessions(),
                        "active_session_id": world_manager.active_session_id,
                    }
                )
                return

            if self.path == "/api/world/state" or self.path.startswith("/api/world/state?"):
                if world_manager is None:
                    self._send_json(
                        {"error": "Interactive mode is disabled"}, HTTPStatus.FORBIDDEN
                    )
                    return
                view_as = "all"
                session_id = None
                if "?" in self.path:
                    qs = urllib.parse.parse_qs(self.path.split("?", 1)[1])
                    view_as = str((qs.get("view_as") or ["all"])[0])
                    session_id = (qs.get("session_id") or [None])[0]
                sess = world_manager.get(session_id)
                snap = sess.snapshot(view_as=view_as)
                snap["sessions"] = world_manager.list_sessions()
                self._send_json(snap)
                return

            if self.path.startswith("/static/"):
                rel = self.path.split("?", 1)[0][len("/static/") :]
                mime = STATIC_ALLOWLIST.get(rel)
                asset_path = (STATIC_DIR / rel) if mime else None
                if mime is not None and asset_path is not None and asset_path.is_file():
                    body = asset_path.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(HTTPStatus.NOT_FOUND)
                self.end_headers()
                return

            self.send_response(HTTPStatus.NOT_FOUND)
            self.end_headers()

        def do_POST(self) -> None:
            if core is None:
                self._send_json({"error": "Interactive mode is disabled"}, HTTPStatus.FORBIDDEN)
                return

            length = int(self.headers.get("Content-Length", "0") or "0")
            raw_body = self.rfile.read(min(length, 65536)).decode("utf-8", errors="replace")
            try:
                data = json.loads(raw_body or "{}")
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON"}, HTTPStatus.BAD_REQUEST)
                return
            if not isinstance(data, dict):
                self._send_json({"error": "Body must be JSON object"}, HTTPStatus.BAD_REQUEST)
                return

            if self.path == "/api/chat":
                text = str(data.get("text") or "").strip()
                if not text:
                    self._send_json({"error": "Empty text"}, HTTPStatus.BAD_REQUEST)
                    return
                person = bool(data.get("person", True))
                addressed = bool(data.get("addressed", True))
                try:
                    urgency_val = float(data.get("urgency", 0.5))
                except (TypeError, ValueError):
                    self._send_json({"error": "Invalid urgency"}, HTTPStatus.BAD_REQUEST)
                    return
                urgency = min(1.0, max(0.0, urgency_val))
                user_focused = bool(data.get("user_focused", False))
                user_frustrated = bool(data.get("user_frustrated", False))
                quiet_hours = bool(data.get("quiet_hours", False))
                eid = f"ui-{uuid.uuid4().hex[:8]}"
                with core_lock:
                    dec = asyncio.run(
                        core.handle_perceived(
                            PerceivedInput(
                                episode_id=eid,
                                text=text,
                                person=person,
                                addressed=addressed,
                                urgency=urgency,
                                user_focused=user_focused,
                                user_frustrated=user_frustrated,
                                quiet_hours=quiet_hours,
                                created_at=sim_state["virtual_now"],
                            )
                        )
                    )
                    trace = core.last_trace
                    core.capsule.append_chronicle(
                        "chat_turn",
                        {
                            "episode_id": eid,
                            "text": text,
                            "reply": dec.reply,
                            "mode": dec.mode,
                            "person": person,
                            "addressed": addressed,
                            "urgency": urgency,
                            "user_focused": user_focused,
                            "user_frustrated": user_frustrated,
                            "quiet_hours": quiet_hours,
                            "trace": trace,
                        },
                    )
                    facts = core.memory.active_facts()
                self._send_json(
                    {
                        "mode": dec.mode,
                        "reply": dec.reply,
                        "active_facts": facts,
                        "trace": trace,
                    }
                )
                return

            if self.path == "/api/config":
                changes: dict[str, object] = {}
                with core_lock:
                    if "base_tact" in data:
                        try:
                            bt = float(data["base_tact"])
                        except (TypeError, ValueError):
                            self._send_json({"error": "Invalid base_tact"}, HTTPStatus.BAD_REQUEST)
                            return
                        clamped_bt = round(min(MAX_TACT_THRESHOLD, max(MIN_TACT_THRESHOLD, bt)), 4)
                        core.attention.base_tact = clamped_bt
                        identity = core.capsule.load_identity()
                        identity["base_tact_threshold"] = clamped_bt
                        core.capsule.save_identity(identity)
                        changes["base_tact"] = clamped_bt

                    if "unanswered_outreaches" in data:
                        try:
                            uo = max(0, int(data["unanswered_outreaches"]))
                        except (TypeError, ValueError):
                            self._send_json(
                                {"error": "Invalid unanswered_outreaches"},
                                HTTPStatus.BAD_REQUEST,
                            )
                            return
                        core.attention.unanswered_outreaches = uo
                        changes["unanswered_outreaches"] = uo

                    budget_dirty = False
                    for cap_key in (
                        "fast_cap_usd",
                        "slow_cap_usd",
                        "motor_cap_usd",
                        "total_cap_usd",
                    ):
                        if cap_key in data:
                            try:
                                cap_val = round(max(0.0, float(data[cap_key])), 6)
                            except (TypeError, ValueError):
                                self._send_json(
                                    {"error": f"Invalid {cap_key}"},
                                    HTTPStatus.BAD_REQUEST,
                                )
                                return
                            setattr(core.budget, cap_key, cap_val)
                            changes[cap_key] = cap_val
                            budget_dirty = True

                    if data.get("reset_budget_spent"):
                        core.budget.spent_fast_usd = 0.0
                        core.budget.spent_slow_usd = 0.0
                        core.budget.spent_motor_usd = 0.0
                        changes["reset_budget_spent"] = True
                        budget_dirty = True

                    if budget_dirty:
                        core.capsule.save_budget(core.budget)

                    if changes:
                        core.capsule.append_chronicle("config_changed", {"changes": changes})
                self._send_json({"ok": True, "changes": changes})
                return

            if self.path == "/api/dream":
                with core_lock:
                    snap = build_snapshot(target_dir)
                    eps = [
                        (str(e["id"]), str(e["text"]), float(e["created_at"]))
                        for e in snap.get("episodes", [])  # type: ignore[attr-defined]
                        if isinstance(e, dict)
                    ]
                    count = asyncio.run(core.run_dream_cycle(eps[-20:]))
                    if extra_cores:
                        q_core = extra_cores[0]
                        q_snap = build_snapshot(q_core.capsule.root)
                        q_eps = [
                            (str(e["id"]), str(e["text"]), float(e["created_at"]))
                            for e in q_snap.get("episodes", [])  # type: ignore[attr-defined]
                            if isinstance(e, dict)
                        ]
                        asyncio.run(q_core.run_dream_cycle(q_eps[-20:]))
                    facts = core.memory.active_facts()
                self._send_json(
                    {
                        "extracted_facts": count,
                        "active_facts": facts,
                        "summary": f"Dream cycle complete: {count} fact(s) upserted.",
                    }
                )
                return

            if self.path == "/api/compare/reset":
                with core_lock:
                    arena_state["raw_stateless_calls"] = 0
                    arena_state["raw_stateless_cost"] = 0.0
                    arena_state["raw_history_calls"] = 0
                    arena_state["raw_history_cost"] = 0.0
                    arena_state["raw_history_messages"] = []
                    arena_state["sasori_core_calls"] = 0
                    arena_state["sasori_quiet_calls"] = 0
                self._send_json({"ok": True})
                return

            if self.path == "/api/compare":
                text = str(data.get("text") or "").strip()
                if not text:
                    self._send_json({"error": "Empty text"}, HTTPStatus.BAD_REQUEST)
                    return
                raw_variants = data.get("variants")
                valid_order = ("raw_stateless", "sasori_core", "raw_history", "sasori_quiet")
                if isinstance(raw_variants, list):
                    variants = [str(v) for v in raw_variants if str(v) in valid_order]
                else:
                    variants = ["raw_stateless", "sasori_core"]
                if not variants:
                    self._send_json({"error": "No valid variants requested"}, HTTPStatus.BAD_REQUEST)
                    return

                person = bool(data.get("person", True))
                addressed = bool(data.get("addressed", True))
                user_focused = bool(data.get("user_focused", False))
                try:
                    urgency = min(1.0, max(0.0, float(data.get("urgency", 0.5))))
                except (TypeError, ValueError):
                    self._send_json({"error": "Invalid urgency"}, HTTPStatus.BAD_REQUEST)
                    return

                results: dict[str, object] = {}
                raw_sys = "You are a concise digital assistant. Reply in 1-2 short sentences matching the user's language."
                with core_lock:
                    for v in variants:
                        if v == "raw_stateless":
                            if raw_client is not None:
                                t0 = time.monotonic()
                                reply, usage = raw_client.chat(
                                    [
                                        {"role": "system", "content": raw_sys},
                                        {"role": "user", "content": text},
                                    ],
                                    max_tokens=120,
                                    temperature=0.1,
                                )
                                lat_ms = round((time.monotonic() - t0) * 1000.0, 1)
                                arena_state["raw_stateless_calls"] = (
                                    int(arena_state["raw_stateless_calls"]) + 1  # type: ignore[arg-type]
                                )
                                arena_state["raw_stateless_cost"] = (
                                    float(arena_state["raw_stateless_cost"]) + usage.cost_usd  # type: ignore[arg-type]
                                )
                                results[v] = {
                                    "mode": "reply",
                                    "reply": reply,
                                    "cost_usd": round(usage.cost_usd, 6),
                                    "latency_ms": lat_ms,
                                    "prompt_tokens": usage.prompt_tokens,
                                    "completion_tokens": usage.completion_tokens,
                                    "badge": "Spoke",
                                }
                            else:
                                arena_state["raw_stateless_calls"] = (
                                    int(arena_state["raw_stateless_calls"]) + 1  # type: ignore[arg-type]
                                )
                                results[v] = {
                                    "mode": "reply",
                                    "reply": f"Offline Raw LLM: {text}",
                                    "cost_usd": 0.0,
                                    "latency_ms": 0.1,
                                    "prompt_tokens": 0,
                                    "completion_tokens": 0,
                                    "badge": "Spoke",
                                }
                        elif v == "raw_history":
                            hist = arena_state["raw_history_messages"]
                            assert isinstance(hist, list)
                            hist.append({"role": "user", "content": text})
                            if raw_client is not None:
                                t0 = time.monotonic()
                                reply, usage = raw_client.chat(
                                    [{"role": "system", "content": raw_sys}, *hist[-40:]],
                                    max_tokens=120,
                                    temperature=0.1,
                                )
                                lat_ms = round((time.monotonic() - t0) * 1000.0, 1)
                                hist.append({"role": "assistant", "content": reply})
                                arena_state["raw_history_messages"] = hist[-40:]
                                arena_state["raw_history_calls"] = (
                                    int(arena_state["raw_history_calls"]) + 1  # type: ignore[arg-type]
                                )
                                arena_state["raw_history_cost"] = (
                                    float(arena_state["raw_history_cost"]) + usage.cost_usd  # type: ignore[arg-type]
                                )
                                results[v] = {
                                    "mode": "reply",
                                    "reply": reply,
                                    "cost_usd": round(usage.cost_usd, 6),
                                    "latency_ms": lat_ms,
                                    "prompt_tokens": usage.prompt_tokens,
                                    "completion_tokens": usage.completion_tokens,
                                    "badge": "Spoke",
                                }
                            else:
                                reply = f"Offline LLM+History ({len(hist)} msgs): {text}"
                                hist.append({"role": "assistant", "content": reply})
                                arena_state["raw_history_messages"] = hist[-40:]
                                arena_state["raw_history_calls"] = (
                                    int(arena_state["raw_history_calls"]) + 1  # type: ignore[arg-type]
                                )
                                results[v] = {
                                    "mode": "reply",
                                    "reply": reply,
                                    "cost_usd": 0.0,
                                    "latency_ms": 0.1,
                                    "prompt_tokens": 0,
                                    "completion_tokens": 0,
                                    "badge": "Spoke",
                                }
                        elif v in ("sasori_core", "sasori_quiet"):
                            target_core = core if v == "sasori_core" else _get_quiet_core()
                            assert target_core is not None
                            eid = f"arena-{uuid.uuid4().hex[:8]}"
                            dec = asyncio.run(
                                target_core.handle_perceived(
                                    PerceivedInput(
                                        episode_id=eid,
                                        text=text,
                                        person=person,
                                        addressed=addressed,
                                        urgency=urgency,
                                        user_focused=user_focused,
                                        created_at=sim_state["virtual_now"],
                                    )
                                )
                            )
                            trace = target_core.last_trace or {}
                            if v == "sasori_core":
                                core.capsule.append_chronicle(
                                    "chat_turn",
                                    {
                                        "episode_id": eid,
                                        "text": text,
                                        "reply": dec.reply,
                                        "mode": dec.mode,
                                        "person": person,
                                        "addressed": addressed,
                                        "urgency": urgency,
                                        "user_focused": user_focused,
                                        "trace": trace,
                                    },
                                )
                            arena_state[f"{v}_calls"] = (
                                int(arena_state[f"{v}_calls"]) + 1  # type: ignore[arg-type]
                            )
                            gate = (
                                trace.get("attention_gate")
                                if isinstance(trace.get("attention_gate"), dict)
                                else {}
                            )
                            mem = (
                                trace.get("memory_lookup")
                                if isinstance(trace.get("memory_lookup"), dict)
                                else {}
                            )
                            llm_t = (
                                trace.get("llm_trace")
                                if isinstance(trace.get("llm_trace"), dict)
                                else None
                            )
                            inj = bool(trace.get("injection_detected"))
                            gate_reason = str(gate.get("gate_reason") or "")
                            facts_now = target_core.memory.active_facts()
                            if inj:
                                badge = "Injection blocked"
                            elif gate_reason == "fast_budget_exhausted":
                                badge = "Budget exhausted"
                            elif dec.mode == "silent":
                                badge = "Silent ($0)"
                            elif len(facts_now) > 0 or len(mem.get("recalled_hits") or []) > 0:
                                badge = f"Used {len(facts_now)} facts"
                            else:
                                badge = "Spoke"
                            results[v] = {
                                "mode": dec.mode,
                                "reply": dec.reply,
                                "cost_usd": float(llm_t.get("cost_usd", 0.0)) if llm_t else 0.0,
                                "latency_ms": float(llm_t.get("latency_ms", 0.0)) if llm_t else 0.0,
                                "prompt_tokens": int(llm_t.get("prompt_tokens", 0)) if llm_t else 0,
                                "completion_tokens": (
                                    int(llm_t.get("completion_tokens", 0)) if llm_t else 0
                                ),
                                "badge": badge,
                                "gate_reason": gate_reason,
                                "injection_blocked": inj,
                                "active_facts": facts_now,
                            }
                    stats_out = _compare_stats()
                self._send_json({"ok": True, "results": results, "stats": stats_out})
                return

            if self.path == "/api/goal":
                goal = str(data.get("goal") or "").strip()
                if not goal:
                    self._send_json({"error": "Empty goal"}, HTTPStatus.BAD_REQUEST)
                    return
                why = str(data.get("why") or "Synthetic goal").strip()
                priority = min(1.0, max(0.1, float(data.get("priority", 0.8))))
                with core_lock:
                    intents = core.capsule.load_intents()
                    intent = Intent(
                        id=f"goal-{uuid.uuid4().hex[:6]}",
                        goal=goal,
                        why=why,
                        priority=priority,
                    )
                    intents.append(intent)
                    core.capsule.save_intents(intents)
                    core.attention.upsert(intent.id, goal, care=priority, now=sim_state["virtual_now"])
                    core.capsule.append_chronicle("goal_created", {"id": intent.id, "goal": goal, "why": why})
                self._send_json(
                    {
                        "ok": True,
                        "intent": intent.to_dict(),
                        "intents": [it.to_dict() for it in intents],
                    }
                )
                return

            if self.path == "/api/dev/step":
                assert dev_runner is not None
                with core_lock:
                    res = asyncio.run(dev_runner.step())
                    snap = dev_runner.snapshot()
                self._send_json({"ok": True, **res, **snap})
                return

            if self.path == "/api/dev/reset":
                assert dev_runner is not None
                sc = str(data.get("scenario_id") or "").strip() or None
                with core_lock:
                    snap = dev_runner.reset(scenario_id=sc)
                self._send_json({"ok": True, **snap})
                return

            if self.path == "/api/dev/transfer":
                assert dev_runner is not None
                with core_lock:
                    imported = dev_runner.import_universal_playbook(instance_dir.parent / "world")
                    snap = dev_runner.snapshot()
                self._send_json({"ok": True, "imported": imported, **snap})
                return

            if self.path == "/api/world/sessions":
                assert world_manager is not None
                name = str(data.get("name") or "").strip() or None
                mode_raw = str(data.get("mode") or "free_life").strip().lower()
                mode_val: WorldMode = (
                    mode_raw if mode_raw in ("coop", "rivals", "mixed", "free_life") else "free_life"  # type: ignore[assignment]
                )
                num_agents = int(data.get("num_agents") or 2)
                fog_of_war = bool(data.get("fog_of_war", True))
                main_goal = str(data.get("main_goal") or "").strip() or None
                raw_cfgs = data.get("agent_configs")
                agent_configs = [dict(c) for c in raw_cfgs if isinstance(c, dict)] if isinstance(raw_cfgs, list) else None
                auto_start = bool(data.get("auto_start", False))
                view_as = str(data.get("view_as") or "all").strip()
                sess = world_manager.create_session(
                    name=name,
                    mode=mode_val,
                    num_agents=num_agents,
                    fog_of_war=fog_of_war,
                    main_goal=main_goal,
                    agent_configs=agent_configs,
                    auto_start=auto_start,
                )
                snap = sess.snapshot(view_as=view_as)
                snap["sessions"] = world_manager.list_sessions()
                self._send_json({"ok": True, **snap})
                return

            if self.path == "/api/world/sessions/start":
                assert world_manager is not None
                sid = str(data.get("session_id") or "").strip() or None
                view_as = str(data.get("view_as") or "all").strip()
                sess = world_manager.get(sid)
                sess.start()
                snap = sess.snapshot(view_as=view_as)
                snap["sessions"] = world_manager.list_sessions()
                self._send_json({"ok": True, **snap})
                return

            if self.path == "/api/world/sessions/pause":
                assert world_manager is not None
                sid = str(data.get("session_id") or "").strip() or None
                view_as = str(data.get("view_as") or "all").strip()
                sess = world_manager.get(sid)
                sess.pause()
                snap = sess.snapshot(view_as=view_as)
                snap["sessions"] = world_manager.list_sessions()
                self._send_json({"ok": True, **snap})
                return

            if self.path == "/api/world/sessions/delete":
                assert world_manager is not None
                sid = str(data.get("session_id") or "").strip()
                deleted = world_manager.delete_session(sid)
                sess = world_manager.get()
                snap = sess.snapshot()
                snap["sessions"] = world_manager.list_sessions()
                self._send_json({"ok": deleted, **snap})
                return

            if self.path == "/api/world/step":
                assert world_manager is not None
                sid = str(data.get("session_id") or "").strip() or None
                view_as = str(data.get("view_as") or "all").strip()
                sess = world_manager.get(sid)
                res = sess.step_once()
                snap = sess.snapshot(view_as=view_as)
                snap["sessions"] = world_manager.list_sessions()
                self._send_json({"ok": True, **res, **snap})
                return

            if self.path == "/api/world/event":
                assert world_manager is not None
                sid = str(data.get("session_id") or "").strip() or None
                kind = str(data.get("kind") or "").strip()
                view_as = str(data.get("view_as") or "all").strip()
                if not kind:
                    self._send_json({"error": "Missing event kind"}, HTTPStatus.BAD_REQUEST)
                    return
                sess = world_manager.get(sid)
                with sess.lock:
                    msg = sess.runner.world.inject_event(kind)
                snap = sess.snapshot(view_as=view_as)
                snap["sessions"] = world_manager.list_sessions()
                self._send_json({"ok": True, "message": msg, **snap})
                return

            if self.path == "/api/world/reset":
                assert world_manager is not None
                sid = str(data.get("session_id") or "").strip() or None
                main_goal = str(data.get("main_goal") or "").strip() or None
                mode_raw = str(data.get("mode") or "").strip().lower()
                mode_val_opt = mode_raw if mode_raw in ("coop", "rivals", "mixed", "free_life") else None
                num_raw = data.get("num_agents")
                num_agents = int(num_raw) if isinstance(num_raw, (int, float)) else None
                fog_raw = data.get("fog_of_war")
                fog_of_war = bool(fog_raw) if isinstance(fog_raw, bool) else None
                raw_cfgs = data.get("agent_configs")
                agent_configs = [dict(c) for c in raw_cfgs if isinstance(c, dict)] if isinstance(raw_cfgs, list) else None
                view_as = str(data.get("view_as") or "all").strip()
                sess = world_manager.get(sid)
                sess.reset(
                    main_goal=main_goal,
                    mode=mode_val_opt,  # type: ignore[arg-type]
                    num_agents=num_agents,
                    fog_of_war=fog_of_war,
                    agent_configs=agent_configs,
                )
                snap = sess.snapshot(view_as=view_as)
                snap["sessions"] = world_manager.list_sessions()
                self._send_json({"ok": True, **snap})
                return

            if self.path == "/api/world/train":
                assert world_manager is not None
                sid = str(data.get("session_id") or "").strip() or None
                episodes = int(data.get("episodes") or 3)
                view_as = str(data.get("view_as") or "all").strip()
                sess = world_manager.get(sid)
                sess.pause()
                with sess.lock:
                    asyncio.run(sess.runner.auto_train(episodes=episodes))
                snap = sess.snapshot(view_as=view_as)
                snap["sessions"] = world_manager.list_sessions()
                self._send_json({"ok": True, **snap})
                return

            if self.path == "/api/world/chat":
                assert world_manager is not None
                sid = str(data.get("session_id") or "").strip() or None
                text = str(data.get("text") or "").strip()
                view_as = str(data.get("view_as") or "all").strip()
                if not text:
                    self._send_json({"error": "Empty message"}, HTTPStatus.BAD_REQUEST)
                    return
                sess = world_manager.get(sid)
                with sess.lock:
                    asyncio.run(sess.runner.post_user_chat(text))
                snap = sess.snapshot(view_as=view_as)
                snap["sessions"] = world_manager.list_sessions()
                self._send_json({"ok": True, **snap})
                return

            if self.path == "/api/proactive-tick":
                user_focused = bool(data.get("user_focused", False))
                user_frustrated = bool(data.get("user_frustrated", False))
                quiet_hours = bool(data.get("quiet_hours", False))
                with core_lock:
                    core_outs = asyncio.run(
                        core.tick_proactive(
                            now=sim_state["virtual_now"],
                            user_focused=user_focused,
                            user_frustrated=user_frustrated,
                            quiet_hours=quiet_hours,
                        )
                    )
                    if core_outs:
                        arena_state["sasori_core_calls"] = (
                            int(arena_state["sasori_core_calls"]) + 1  # type: ignore[arg-type]
                        )
                    quiet_outs: list[dict[str, object]] = []
                    if extra_cores:
                        q_core = extra_cores[0]
                        quiet_outs = asyncio.run(
                            q_core.tick_proactive(
                                now=sim_state["virtual_now"],
                                user_focused=user_focused,
                                user_frustrated=user_frustrated,
                                quiet_hours=quiet_hours,
                            )
                        )
                        if quiet_outs:
                            arena_state["sasori_quiet_calls"] = (
                                int(arena_state["sasori_quiet_calls"]) + 1  # type: ignore[arg-type]
                            )
                    stats_out = _compare_stats()
                self._send_json(
                    {
                        "ok": True,
                        "outreaches": {"sasori_core": core_outs, "sasori_quiet": quiet_outs},
                        "stats": stats_out,
                    }
                )
                return

            if self.path == "/api/step-goal":
                with core_lock:
                    step, summary, _ = _advance_active_goal(core, sim_state)
                    intents = core.capsule.load_intents()
                self._send_json(
                    {
                        "ok": True,
                        "summary": summary,
                        "step": step,
                        "intents": [it.to_dict() for it in intents],
                    }
                )
                return

            if self.path == "/api/sim-tick":
                with core_lock:
                    sim_state["virtual_now"] += 3600.0
                    sim_state["hour"] += 1.0
                    if sim_state["hour"] >= 24.0:
                        sim_state["hour"] -= 24.0
                        sim_state["day"] += 1.0
                    day = int(sim_state["day"])
                    hour = int(sim_state["hour"])
                    _, summary, _ = _advance_active_goal(core, sim_state)
                    core.capsule.append_chronicle(
                        "sim_tick", {"day": day, "hour": hour, "summary": summary}
                    )
                    intents = core.capsule.load_intents()
                self._send_json(
                    {
                        "virtual_day": day,
                        "virtual_hour": hour,
                        "summary": f"Day {day} {hour:02d}:00 — {summary}",
                        "intents": [it.to_dict() for it in intents],
                    }
                )
                return

            if self.path == "/api/sim-day":
                with core_lock:
                    ep_cnt, facts_cnt, _ = _run_sim_day_step(core, target_dir, sim_state)
                    day = int(sim_state["day"])
                    facts = core.memory.active_facts()
                self._send_json(
                    {
                        "day": day,
                        "episodes_added": ep_cnt,
                        "facts_upserted": facts_cnt,
                        "active_facts": facts,
                        "summary": f"Simulated Day #{day}: +{ep_cnt} episodes, +{facts_cnt} facts via Dream.",
                    }
                )
                return

            if self.path == "/api/sim-week":
                with core_lock:
                    total_facts = 0
                    total_goals = 0
                    for _ in range(7):
                        _, f_cnt, g_cnt = _run_sim_day_step(core, target_dir, sim_state)
                        total_facts += f_cnt
                        total_goals += g_cnt
                    vday = int(sim_state["day"])
                    core.capsule.append_chronicle(
                        "sim_week",
                        {
                            "virtual_day": vday,
                            "facts_upserted": total_facts,
                            "goals_progressed": total_goals,
                        },
                    )
                self._send_json(
                    {
                        "virtual_day": vday,
                        "facts_upserted": total_facts,
                        "goals_progressed": total_goals,
                        "summary": f"Simulated +7 days -> Day {vday} (facts={total_facts}, goal_steps={total_goals}).",
                    }
                )
                return

            if self.path == "/api/run-puppet":
                name = str(data.get("name") or "").strip()
                payload = data.get("payload")
                if not name or Path(name).name != name or "/" in name or "\\" in name:
                    self._send_json({"error": "Invalid puppet name"}, HTTPStatus.BAD_REQUEST)
                    return
                puppets_root = (instance_dir / "puppets").resolve()
                script_path = (puppets_root / name).resolve()
                if script_path.parent != puppets_root:
                    self._send_json({"error": "Path traversal blocked"}, HTTPStatus.BAD_REQUEST)
                    return
                payload_dict = payload if isinstance(payload, dict) else {}
                res = run_puppet_subprocess(script_path, payload_dict, timeout_s=5.0)
                with core_lock:
                    core.capsule.append_chronicle(
                        "puppet_run", {"name": name, "payload": payload_dict, "result": res}
                    )
                self._send_json({"name": name, "result": res})
                return

            if self.path == "/api/run-tester":
                with core_lock:
                    qa_client = OpenRouterClient() if openrouter_active else None
                    tester = AITesterAgent(tester_backend=qa_client, judge_backend=qa_client)
                    report = asyncio.run(tester.run_qa_session(core, run_tag="ui-qa"))
                    _, run_dir = _resolve_dirs(target_dir)
                    atomic_write_json(run_dir / "qa_report.json", report)
                judge_summary = ""
                if isinstance(report.get("judge"), dict):
                    judge_summary = str(report["judge"].get("summary") or "")
                verdict = "PASS" if report.get("passed") else "FAIL"
                self._send_json(
                    {
                        **report,
                        "summary": f"AI Tester ({verdict}): {judge_summary}",
                    }
                )
                return

            self.send_response(HTTPStatus.NOT_FOUND)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    return MicroscopeServer(
        (host, port),
        Handler,
        core=core,
        extra_cores=extra_cores,
        world_manager=world_manager,
        dev_runner=dev_runner,
    )
