"""Tests for the deterministic monitor loop (coherence ground truth)."""

from __future__ import annotations

from pathlib import Path

from sasori.core.proactive import ProactiveAgent
from sasori.runtime.monitor import (
    CriticLoop,
    LoopVerdict,
    LoopVerdictSchema,
    MergeGate,
    MonitorLoop,
    ResponsibilityLoop,
    ResponsibilitySlices,
    _count_invalid_py_files,
)
from sasori.sandbox.digital_habitat import DigitalHabitatEnv


def test_count_invalid_py_files_detects_broken_code(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "broken.py").write_text("def f(:\n", encoding="utf-8")
    (ws / "ok.py").write_text("def f():\n    return 1\n", encoding="utf-8")

    assert _count_invalid_py_files(ws) == 1


def test_count_invalid_py_files_skips_pycache(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    cache = ws / "__pycache__"
    cache.mkdir(parents=True)
    (cache / "broken.py").write_text("def f(:\n", encoding="utf-8")

    assert _count_invalid_py_files(ws) == 0


def test_monitor_tick_lowers_coherence_on_invalid_files(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    env = DigitalHabitatEnv(ws, habitat_dir=tmp_path / "hab")
    # Place the broken file AFTER env creation: DevSandboxEnv seeds the
    # workspace, which would wipe a pre-existing file.
    (env.workspace_dir / "broken.py").write_text("def f(:\n", encoding="utf-8")
    agent = ProactiveAgent("o1-agent", tmp_path / "cap")

    monitor = MonitorLoop()
    report = monitor.run_tick(
        agent,
        env,
        budget_ratio=1.0,
        tests_healthy=True,
        dirty_files_count=0,
        known_files_count=0,
        total_files_count=1,
    )

    assert report["invalid_files"] == 1
    assert report["coherence"] < 1.0
    assert isinstance(report["volition_gate_open"], bool)
    agent.close()


def test_merge_gate_silent_is_empty_element() -> None:
    gate = MergeGate(epoch=1)
    verdict = LoopVerdict.silent("critic", based_on_epoch=1)
    decision = gate.admit(verdict, phase="idle")
    assert not decision.admitted
    assert decision.reason == "silent"
    assert gate.format_inner([decision]) is None


def test_merge_gate_rejects_stale_epoch() -> None:
    gate = MergeGate(epoch=2)
    stale = LoopVerdict.emit("critic", "risk", "broken tests", based_on_epoch=1)
    decision = gate.admit(stale, phase="dialogue")
    assert not decision.admitted
    assert decision.reason == "stale_epoch"


def test_merge_gate_blocks_echo_chamber_in_same_epoch() -> None:
    gate = MergeGate(epoch=1)
    gate.record_emitted_event("critic", "evt-10")
    echo = LoopVerdict.emit(
        "critic", "risk", "looping", based_on_epoch=1, cause_event_id="evt-10"
    )
    decision = gate.admit(echo, phase="dialogue")
    assert not decision.admitted
    assert decision.reason == "echo_chamber"

    # A different origin reacting to evt-10 is allowed.
    other = LoopVerdict.emit(
        "memory", "context", "related episode", based_on_epoch=1, cause_event_id="evt-10"
    )
    assert gate.admit(other, phase="dialogue").admitted


def test_merge_gate_phase_filter_and_idle_cooldown() -> None:
    gate = MergeGate(epoch=1)
    urge = LoopVerdict.emit("self", "urge", "explore context graph", based_on_epoch=1)
    ctx = LoopVerdict.emit("memory", "context", "past note", based_on_epoch=1)
    risk = LoopVerdict.emit("monitor", "risk", "syntax error", based_on_epoch=1)

    # In dialogue, urge is deferred to urge_slot, context and risk pass.
    assert gate.admit(urge, phase="dialogue", now=100.0).reason == "deferred_to_urge_slot"
    assert gate.admit(ctx, phase="dialogue", now=100.0).admitted
    assert gate.admit(risk, phase="busy", now=100.0).admitted
    assert not gate.admit(ctx, phase="busy", now=100.0).admitted

    # Entering idle flushes urge_slot once and moves to idle_cooldown.
    flushed = gate.flush_urge_slot(phase="idle", now=110.0)
    assert flushed is not None and flushed.admitted and flushed.kind == "urge"
    assert gate.idle_state == "cooldown"

    # In cooldown, context/urge are blocked, only risk passes.
    assert gate.admit(ctx, phase="idle", now=120.0).reason == "idle_cooldown"
    assert gate.admit(risk, phase="idle", now=120.0).admitted

    # A new user turn reopens idle outreach.
    gate.advance_epoch(new_user_turn=True)
    assert gate.idle_state == "open"


def test_merge_gate_urge_slot_expires_on_ttl() -> None:
    gate = MergeGate(epoch=1)
    urge = LoopVerdict.emit("self", "urge", "check old note", based_on_epoch=1)
    gate.admit(urge, phase="dialogue", now=10.0, urge_ttl_s=5.0)
    assert gate.flush_urge_slot(phase="idle", now=20.0) is None
    assert gate.urge_slot is None


def test_merge_gate_format_inner_caps_at_one_by_priority() -> None:
    gate = MergeGate(epoch=1)
    d_ctx = gate.admit(
        LoopVerdict.emit("memory", "context", "old fact", based_on_epoch=1),
        phase="idle",
    )
    d_risk = gate.admit(
        LoopVerdict.emit("monitor", "risk", "tests failing", based_on_epoch=1),
        phase="idle",
    )
    inner = gate.format_inner([d_ctx, d_risk])
    assert inner is not None
    assert "source=monitor kind=risk" in inner
    assert "tests failing" in inner
    assert "old fact" not in inner


def test_critic_propose_emits_risk_on_failures(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    env = DigitalHabitatEnv(ws, habitat_dir=tmp_path / "hab")
    agent = ProactiveAgent("critic-agent", tmp_path / "cap")
    agent.failed_actions = 2
    critic = CriticLoop()
    verdict = critic.propose(agent, env, epoch=3)
    assert verdict.origin == "critic"
    assert verdict.speak is True
    assert verdict.kind == "risk"
    assert verdict.based_on_epoch == 3
    agent.close()


def test_critic_silent_when_calm(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    env = DigitalHabitatEnv(ws, habitat_dir=tmp_path / "hab")
    agent = ProactiveAgent("critic-agent", tmp_path / "cap")
    critic = CriticLoop()
    # No failures, episode not done -> SILENT -> gated out.
    assert critic.run_tick(agent, env) is None
    agent.close()


def test_responsibility_slices_cas_prevents_stale_overwrite() -> None:
    slices = ResponsibilitySlices()
    assert slices.apply_patch("self", {"will_mode": "BUILD"}, expected_rev=0) is True
    assert slices.revs["self"] == 1
    # Stale expected_rev=0 must fail instead of silently overwriting.
    assert slices.apply_patch("self", {"will_mode": "EXPLORE"}, expected_rev=0) is False
    assert slices.self_slice["will_mode"] == "BUILD"


def test_responsibility_loop_captures_quotes_and_voice_exemplars(tmp_path: Path) -> None:
    agent = ProactiveAgent("resp-agent", tmp_path / "cap")
    agent.recent_says.append("Фіксуємо план і рухаємось далі.")
    agent.umwelt.commit_will(
        mode="BUILD", commitment="wire loops", rationale="step 4", resolve=0.7
    )
    gate = MergeGate(epoch=1)
    loop = ResponsibilityLoop()
    verdicts = loop.run_tick(
        agent,
        gate=gate,
        recent_user_text="не переписуй історію",
        phase="dialogue",
    )
    assert len(verdicts) == 3
    assert loop.slices.self_slice["voice_exemplars"] == ["Фіксуємо план і рухаємось далі."]
    assert loop.slices.rel_slice["live_quotes"] == ["не переписуй історію"]
    assert any(v.origin == "rel" and v.speak and "«не переписуй історію»" in v.text for v in verdicts)
    agent.close()


def test_loop_verdict_schema_first_token_commitment() -> None:
    props = list(LoopVerdictSchema.model_json_schema()["properties"].keys())
    assert props[0] == "verdict"

    silent_v = LoopVerdictSchema(verdict="SILENT").to_verdict("critic", based_on_epoch=2)
    assert silent_v.speak is False
    assert silent_v.based_on_epoch == 2

    signal_v = LoopVerdictSchema(
        verdict="SIGNAL", kind="risk", text="fact: tests failed twice"
    ).to_verdict("critic", based_on_epoch=2, cause_event_id="e-9")
    assert signal_v.speak is True
    assert signal_v.kind == "risk"
    assert signal_v.cause_event_id == "e-9"
