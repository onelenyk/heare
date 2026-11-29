"""Tests for SoulEngine, ProactiveAgent soul integration, and Brain Console API."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from sasori.core.proactive import ProactiveAgent
from sasori.core.soul import SoulEngine
from sasori.runtime.fastapi_app import create_fastapi_app
from sasori.tests.test_dependencies import (
    test_sasori_core_has_zero_external_framework_imports,
)


def _dominant_desire_key(desires: object) -> str | None:
    """Extract the dominant desire identifier from a soul snapshot's desires field."""
    if isinstance(desires, dict):
        dominant = desires.get("dominant")
        if isinstance(dominant, str):
            return dominant
        if isinstance(dominant, dict):
            return str(dominant.get("id") or dominant.get("name") or "")
        items = desires.get("items") or desires.get("active") or []
        if isinstance(items, list) and items:
            first = items[0]
            if isinstance(first, dict):
                return str(first.get("id") or first.get("name") or "")
    elif isinstance(desires, list) and desires:
        for item in desires:
            if isinstance(item, dict) and item.get("dominant"):
                return str(item.get("id") or item.get("name") or "")
        first = desires[0]
        if isinstance(first, dict):
            return str(first.get("id") or first.get("name") or "")
    return None


def _has_bored_desire(desires: object) -> bool:
    """Return True if any desire in the snapshot is marked with status 'bored'."""
    items: list[object] = []
    if isinstance(desires, list):
        items = desires
    elif isinstance(desires, dict):
        for key in ("items", "active", "stalled", "all"):
            val = desires.get(key)
            if isinstance(val, list):
                items.extend(val)
    return any(isinstance(d, dict) and d.get("status") == "bored" for d in items)


def test_soul_affect_boredom_breaks_loop_and_switches_desire(tmp_path: Path) -> None:
    """Repeated identical outcomes raise boredom, lower curiosity, and switch/stall desire."""
    soul = SoulEngine("Sasori-Test", tmp_path / "soul.json")
    initial = soul.snapshot()
    initial_curiosity = float(initial["affect"]["curiosity"])
    initial_dominant = _dominant_desire_key(initial["desires"])

    for _ in range(5):
        soul.observe_outcome("list_files", ".", True, "Listed workspace files")

    after_loop = soul.snapshot()
    assert after_loop["affect"]["boredom"] >= 0.5
    assert after_loop["affect"]["curiosity"] < initial_curiosity

    after_dominant = _dominant_desire_key(after_loop["desires"])
    assert (after_dominant != initial_dominant) or _has_bored_desire(after_loop["desires"])

    boredom_before_puppet = float(after_loop["affect"]["boredom"])
    satisfaction_before_puppet = float(after_loop["affect"]["satisfaction"])

    soul.observe_outcome("create_puppet", "helper.py", True, "Created puppet")
    after_puppet = soul.snapshot()
    assert after_puppet["affect"]["satisfaction"] > satisfaction_before_puppet
    assert after_puppet["affect"]["boredom"] < boredom_before_puppet

    soul.observe_outcome("reply", "user", True, "Answered user", user_spoke=True)
    after_user = soul.snapshot()
    assert after_user["affect"]["loneliness"] == 0.0


def test_proactive_agent_has_soul_and_zero_external_imports(tmp_path: Path) -> None:
    """ProactiveAgent exposes SoulEngine and sasori.core remains free of external imports."""
    test_sasori_core_has_zero_external_framework_imports()

    agent = ProactiveAgent("Sasori", tmp_path)
    assert hasattr(agent, "soul")
    snap = agent.soul.snapshot()
    assert "affect" in snap
    assert "desires" in snap
    assert "summary" in snap


def test_brain_console_and_api_endpoints(tmp_path: Path) -> None:
    """Brain Console HTML pages and /api/brain/* endpoints respond with expected payloads."""
    app = create_fastapi_app(tmp_path, use_openrouter=False)
    with TestClient(app) as client:
        r_root = client.get("/")
        assert r_root.status_code == 200
        assert "Sasori" in r_root.text

        r_console = client.get("/console")
        assert r_console.status_code == 200
        assert "Sasori" in r_console.text

        r_state = client.get("/api/brain/state")
        assert r_state.status_code == 200
        state_data = r_state.json()
        assert {"soul", "budget"}.issubset(state_data.keys())
        assert {"affect", "desires", "summary"}.issubset(state_data["soul"].keys())

        r_perceive = client.post("/api/brain/perceive", json={"text": "Привіт, Сасорі"})
        assert r_perceive.status_code == 200
        assert r_perceive.json()["tick"] >= 1

        r_tick = client.post("/api/brain/tick")
        assert r_tick.status_code == 200
        assert r_tick.json()["tick"] >= 2

        r_reset = client.post("/api/brain/reset")
        assert r_reset.status_code == 200
        assert r_reset.json()["tick"] == 0

        r_start = client.post("/api/brain/heartbeat", json={"action": "start"})
        assert r_start.status_code == 200

        r_pause = client.post("/api/brain/heartbeat", json={"action": "pause"})
        assert r_pause.status_code == 200


def test_brain_tick_appends_deterministic_chronicle_trace(tmp_path: Path) -> None:
    """Every brain step leaves one append-only line in the session chronicle.jsonl."""
    import json

    app = create_fastapi_app(tmp_path, use_openrouter=False)
    with TestClient(app) as client:
        r = client.post("/api/brain/perceive", json={"session_id": "s1", "text": "Привіт"})
        assert r.status_code == 200

    # Session s1 is seeded; its capsule lives under target/brain_sessions/default/s1.
    chronicle = tmp_path / "brain_sessions" / "default" / "s1" / "agent" / "chronicle.jsonl"
    assert chronicle.is_file(), f"Expected chronicle at {chronicle}"

    lines = chronicle.read_text(encoding="utf-8").strip().splitlines()
    assert lines, "chronicle should have at least one line after a tick"

    entries = [json.loads(line) for line in lines]
    trace = [e for e in entries if e.get("kind") == "brain_tick"]
    assert trace, "expected at least one brain_tick entry"

    first = trace[0]
    # The stable fields a reader can rely on, independent of UI shape.
    for key in ("session_id", "persona", "mode", "tick", "action", "ok", "affect"):
        assert key in first, f"brain_tick entry missing stable field {key!r}"


def test_create_puppet_rejects_syntax_error(tmp_path: Path) -> None:
    """create_puppet validates Python syntax before saving broken tools."""
    agent = ProactiveAgent("Sasori-Val", tmp_path)
    try:
        res = agent._run_native_tool("create_puppet", "bad.py::print('oops'))")
        assert res is not None
        ok, msg = res
        assert ok is False
        assert "SyntaxError" in msg
        assert not (agent.capsule.puppets_dir / "bad.py").exists()
    finally:
        agent.close()


def test_persona_catalog_distinct_and_default_fallback() -> None:
    """Persona prompts are distinct, and unknown personas fall back to pragmatic."""
    from sasori.core.personas import PERSONAS, persona_prompt

    assert persona_prompt("hacker") != persona_prompt("poet")
    assert persona_prompt("scientist") != persona_prompt("guardian")
    assert persona_prompt("nonexistent") == persona_prompt("pragmatic")
    assert persona_prompt(None) == persona_prompt("pragmatic")
    assert "hacker" in PERSONAS and "poet" in PERSONAS


def test_seed_repo_copies_source_into_session_workspace(tmp_path: Path) -> None:
    """seed_repo copies the project source into the session workspace without touching the real tree."""
    app = create_fastapi_app(tmp_path, use_openrouter=False)
    with TestClient(app) as client:
        r = client.post("/api/brain/seed-repo", json={"session_id": "default"})
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is True
        assert data["copied"] > 50  # the source tree is substantial

        ws = tmp_path / "brain_sessions" / "default" / "default" / "workspace"
        assert (ws / "sasori" / "core" / "proactive.py").is_file()
        assert (ws / "sasori" / "runtime" / "graph.py").is_file()
        assert (ws / "pytest.ini").is_file()
        ini = (ws / "pytest.ini").read_text(encoding="utf-8")
        assert "pythonpath = ." in ini
        assert "asyncio_mode = auto" in ini
        # The real source tree is untouched.
        import sasori as _sasori

        real = Path(_sasori.__file__).resolve().parent
        assert (real / "core" / "proactive.py").is_file()


def test_seed_sessions_carry_distinct_personas(tmp_path: Path) -> None:
    """One session seeds at startup; more are created on demand with a persona."""
    from sasori.runtime.fastapi_app import SEED_SESSIONS

    assert len(SEED_SESSIONS) == 1
    assert SEED_SESSIONS.get("default") == "pragmatic"

    app = create_fastapi_app(tmp_path, use_openrouter=False)
    with TestClient(app) as client:
        r = client.get("/api/brain/sessions")
        assert r.status_code == 200
        by_id = {s["session_id"]: s.get("persona") for s in r.json()["sessions"]}
        assert by_id.get("default") == "pragmatic"

        # A new session created with a persona carries it.
        r2 = client.post(
            "/api/brain/sessions",
            json={"session_id": "s1", "persona": "hacker"},
        )
        assert r2.status_code == 200
        r3 = client.get("/api/brain/sessions")
        by_id2 = {s["session_id"]: s.get("persona") for s in r3.json()["sessions"]}
        assert by_id2.get("s1") == "hacker"
