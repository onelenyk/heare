"""Regression tests for v8 Umwelt, observation novelty, dedup, and stillness fixes."""

from __future__ import annotations

from pathlib import Path

from sasori.core.umwelt import UmweltEngine
from sasori.core.world_model import WorldKnowledge
from sasori.sandbox.digital_habitat import DigitalHabitatEnv


def test_world_knowledge_view_observation_ignores_tick_and_flags_repeat(tmp_path: Path) -> None:
    wm = WorldKnowledge("Sasori-Test", tmp_path / "wm.json")

    first = wm.record_view_observation(
        "inspect_habitat:",
        "Habitat tick=101 | open_challenges=[] | completed=5 | journal_entries=3 | files=[a.py]",
    )
    repeat_diff_tick = wm.record_view_observation(
        "inspect_habitat:",
        "Habitat tick=102 | open_challenges=[] | completed=5 | journal_entries=3 | files=[a.py]",
    )
    changed_files = wm.record_view_observation(
        "inspect_habitat:",
        "Habitat tick=103 | open_challenges=[] | completed=5 | journal_entries=3 | files=[a.py, b.py]",
    )

    assert first is True
    assert repeat_diff_tick is False
    assert changed_files is True


def test_volition_gate_cooldown_and_surprise_acknowledgment(tmp_path: Path) -> None:
    umw = UmweltEngine("Sasori-Test", tmp_path / "umw.json")
    umw.interoception.surprise = 0.80
    umw.commit_will("EXPLORE", "Inspect workspace", "High surprise", 0.6)

    # commit_will acknowledges surprise (* 0.45 -> 0.36) and resets ticks_held=0
    assert umw.interoception.surprise < 0.5
    assert umw.will.ticks_held == 0

    # Even if surprise rises to 0.58 at ticks_held=2, gate respects dwell time (< 3)
    umw.interoception.surprise = 0.58
    umw.will.ticks_held = 2
    assert umw.evaluate_volition_gate() is False

    # At ticks_held >= 3, surprise >= 0.5 opens the gate
    umw.will.ticks_held = 3
    assert umw.evaluate_volition_gate() is True
    assert umw.will.gate_reason.startswith("high_surprise:")

    # Right after set_will (ticks_held=1), even extreme shock (>= 0.85) waits at least 1 real tick
    umw.commit_will("BUILD", "Write module", "Resume", 0.6)
    umw.interoception.surprise = 0.92
    umw.will.ticks_held = 1
    assert umw.evaluate_volition_gate() is False
    umw.will.ticks_held = 2
    assert umw.evaluate_volition_gate() is True
    assert umw.evaluate_volition_gate(has_user_msg=True) is True
    assert umw.will.gate_reason == "user_message"


def test_thread_dedup_per_mode_and_stabilize_completion(tmp_path: Path) -> None:
    umw = UmweltEngine("Sasori-Test", tmp_path / "umw.json")

    t1 = umw.upsert_thread("STABILIZE", "Fix failing tests in function_lister.py")
    t2 = umw.upsert_thread("STABILIZE", "Fix failing tests in function_lister.py now")
    assert t1.id == t2.id

    # New distinct commitment in same mode pauses older active thread in that mode
    t3 = umw.upsert_thread("STABILIZE", "Verify summarizer_tool.py edge cases")
    assert t3.id != t1.id
    active_stabilize = [t for t in umw.threads if t.mode == "STABILIZE" and t.status == "active"]
    assert len(active_stabilize) == 1
    assert active_stabilize[0].id == t3.id

    # Passing run_tests in STABILIZE completes the active STABILIZE thread
    umw.will.active_thread_id = t3.id
    umw.record_outcome(action="run_tests", ok=True, novelty=True, task_family="coding")
    assert t3.status == "completed"
    assert umw.will.volition_gate_open is True
    assert umw.will.gate_reason == "thread_completed"


def test_journal_dedup_and_zero_progress_stillness(tmp_path: Path) -> None:
    env = DigitalHabitatEnv(tmp_path / "habitat")
    ok1, _ = env.execute("Sasori-Test", "record_journal", "Decorator Fix::Excluded decorator lines cleanly.")
    ok2, msg2 = env.execute("Sasori-Test", "record_journal", "Decorator Fix::Excluded decorator lines cleanly.")
    ok3, msg3 = env.execute("Sasori-Test", "record_journal", "Decorator Fix::Excluded decorator lines cleanly now.")

    assert ok1 is True and ok2 is True and ok3 is True
    assert len(env.journal) == 1
    assert "deduplicated" in msg2.lower()
    assert "deduplicated" in msg3.lower()

    # 3 consecutive zero-novelty cycles trigger honest STILLNESS hibernation
    umw = UmweltEngine("Sasori-Test", tmp_path / "umw_still.json")
    for idx in range(4):
        umw.commit_will("EXPLORE", f"Search for more work #{idx}", "No challenges", 0.5)
        umw.record_outcome(action="inspect_habitat", ok=True, novelty=False, task_family="general")

    assert umw.zero_progress_gates >= 3
    assert umw.evaluate_volition_gate() is False
    assert umw.will.mode == "STILLNESS"
    assert umw.will.hibernation_requested is True
    assert umw.will.gate_reason == "zero_progress_stillness"
