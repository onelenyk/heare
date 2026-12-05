"""Tests for Stage 3: qualitative Attention (VERSION=3), 2-phase heartbeat,
MergeGate (epoch/cause_event_id), LoopVerdictSchema, and schedule_wakeup.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from heare.proactive.attention import HELD_AT_MOST, TRACE_KEPT, VERSION, Attention
from heare.proactive.engine import BASE_GAP_S, Engine
from heare.proactive.gate import LoopVerdictSchema, MergeGate
from heare.proactive.intent import CHECK, REMINDER
from heare.proactive.store import Intents
from heare.reactive.tools import reminders as reminder_tools


@dataclass
class _FakeEvent:
    kind: str
    data: dict = field(default_factory=dict)


@dataclass
class _FakeState:
    phase: str = "idle"
    present: bool | None = True
    tasks: dict = field(default_factory=dict)

    def around_any(self, key: str):
        if key == "present":
            return self.present
        return None


def test_attention_v3_qualitative_lifecycle_cap_trace_and_merge():
    att = Attention()
    for i in range(HELD_AT_MOST + 4):
        att.tick(10.0)
        att.feed("task_opened", thing_id=f"t{i}", label=f"Task {i}")
    assert len(att.things) == HELD_AT_MOST

    att.feed("task_failed", thing_id="fail1", label="Deploy failed")
    hot = att.hottest()
    assert hot is not None and hot.id == "fail1"
    assert "Deploy failed" in att.state()

    att.spoke("fail1")
    assert att.thing("fail1").raise_count == 1
    assert att.thing("fail1").evaluated is True
    assert att.hottest() is None or att.hottest().id != "fail1"

    att.engage("fail1")
    assert att.thing("fail1").carried is True

    # Merge two open items
    att.feed("plan_said", thing_id="p1", kind="promise", label="Buy milk")
    att.feed("plan_said", thing_id="p2", kind="promise", label="Buy oat milk")
    assert att.merge("p1", "p2", label="Buy oat milk")
    assert att.thing("p2") is None
    assert att.thing("p1").label == "Buy oat milk"

    # Done removes thing and records trace bounded by TRACE_KEPT
    for i in range(TRACE_KEPT + 5):
        att.feed("task_done", thing_id=f"d{i}", label=f"Done {i}")
    assert len(att.trace) == TRACE_KEPT
    assert att.trace[-1] == f"Done {TRACE_KEPT + 4}"


def test_attention_v2_to_v3_json_migration_and_roundtrip(tmp_path: Path):
    legacy = {
        "version": 2,
        "t": 120.0,
        "things": [{"id": "plan:1", "kind": "promise", "label": "Call mom", "state": "alive"}],
        "wants": [{"verb": "finish", "thing_id": "plan:1", "care": 0.6, "pressing": 0.5, "said": 1, "carried": False, "born": 50.0}],
        "trace": ["Old task"],
        "energy": 0.4,
        "last_spoken": "plan:1",
    }
    path = tmp_path / "attention.json"
    path.write_text(json.dumps(legacy), encoding="utf-8")

    migrated = Attention.load(path)
    item = migrated.thing("plan:1")
    assert item is not None
    assert item.label == "Call mom"
    assert item.born_at == 50.0
    assert item.raise_count == 1
    assert item.evaluated is True
    assert migrated.trace == ["Old task"]

    migrated.save(path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["version"] == VERSION
    assert "energy" not in saved
    assert "wants" not in saved


def test_loop_verdict_schema_first_token_commitment_and_merge_gate():
    fields = list(LoopVerdictSchema.model_fields.keys())
    assert fields[0] == "verdict"

    gate = MergeGate()
    # SILENT never admits and keeps idle_state open
    d_silent = gate.admit(LoopVerdictSchema(verdict="SILENT", text="ignored"), based_on_epoch=0)
    assert not d_silent.admitted and d_silent.reason == "silent"
    assert gate.idle_state == "open"

    # Stale epoch rejected after user turn advances epoch
    snap = gate.epoch
    gate.advance_epoch(new_user_turn=True)
    d_stale = gate.admit(LoopVerdictSchema(verdict="SIGNAL", text="Late remark"), based_on_epoch=snap)
    assert not d_stale.admitted and d_stale.reason == "stale_epoch"

    # Echo chamber guard rejects same cause_event_id in same epoch
    gate.record_emitted_event("engine", "evt-42")
    d_echo = gate.admit(
        LoopVerdictSchema(verdict="SIGNAL", text="Echo"),
        based_on_epoch=gate.epoch,
        cause_event_id="evt-42",
    )
    assert not d_echo.admitted and d_echo.reason == "echo_chamber"

    # Busy phase buffers into urge_slot; idle admits and moves to cooldown
    d_buf = gate.admit(
        LoopVerdictSchema(verdict="SIGNAL", kind="urge", text="Wait for quiet"),
        based_on_epoch=gate.epoch,
        phase="speaking",
        now=100.0,
    )
    assert not d_buf.admitted and d_buf.reason == "buffered_urge"
    assert gate.has_pending_urge(now=150.0)

    d_ok = gate.admit(
        LoopVerdictSchema(verdict="SIGNAL", kind="urge", text="Now"),
        based_on_epoch=gate.epoch,
        phase="idle",
        now=150.0,
    )
    assert d_ok.admitted and gate.idle_state == "cooldown"


def test_engine_two_phase_pulse_silent_preserves_budget_and_cooldown(tmp_path: Path):
    clock = [1_700_000_000.0]
    spoken: list = []
    intents = Intents(tmp_path / "intents.json")
    intents.hold(what="Check server load", why=CHECK, weight=2, not_before=clock[0])

    # Phase 2 returns SILENT -> zero daily budget spent, no cooldown set
    engine = Engine(
        intents,
        state=_FakeState(),
        speak=spoken.append,
        now=lambda: clock[0],
        quiet=("00:00", "00:00"),
        daily_limit=1,
        evaluator=lambda _items: LoopVerdictSchema(verdict="SILENT", text=""),
    )
    engine._deliver_due()
    assert spoken == []
    assert intents.news_delivered(clock[0]) == 0
    assert engine.gate.ready_at is None

    # Next trigger with SIGNAL delivers and consumes daily budget
    intents.hold(what="Disk almost full", why=CHECK, weight=3, not_before=clock[0])
    engine._evaluator = lambda items: LoopVerdictSchema(
        verdict="SIGNAL", kind="urge", text=items[0].what
    )
    engine._deliver_due()
    assert len(spoken) == 1
    assert "Disk almost full" in spoken[0].text
    assert intents.news_delivered(clock[0]) == 1
    assert engine.gate.ready_at == clock[0] + BASE_GAP_S

    # User speaking advances MergeGate epoch and reopens idle_state
    before_epoch = engine.gate.epoch
    engine.note(_FakeEvent(kind="heard", data={"text": "Thanks", "person": True}))
    assert engine.gate.epoch == before_epoch + 1
    assert engine.gate.idle_state == "open"


@pytest.mark.asyncio
async def test_schedule_wakeup_crud_remind_and_check_modes(tmp_path: Path):
    now = 1_700_000_000.0
    store = Intents(tmp_path / "intents.json")

    r_create = await reminder_tools.schedule_wakeup(
        store, now, {"action": "create", "mode": "remind", "text": "Stretch", "in_seconds": 300}
    )
    assert "remind" in r_create
    c_create = await reminder_tools.schedule_wakeup(
        store,
        now,
        {"action": "create", "mode": "check", "text": "Check CI", "in_seconds": 600, "quiet_override": True},
    )
    assert "check" in c_create

    listed = await reminder_tools.schedule_wakeup(store, now, {"action": "list"})
    assert "[remind] Stretch" in listed
    assert "[check] Check CI" in listed

    wakeups = store.wakeups(now)
    assert len(wakeups) == 2
    assert wakeups[0].why == REMINDER
    assert wakeups[1].why == CHECK and wakeups[1].quiet_override is True

    upd = await reminder_tools.schedule_wakeup(
        store, now, {"action": "update", "id": wakeups[1].id, "text": "Check prod CI", "in_seconds": 900}
    )
    assert "Updated" in upd
    assert store.get(wakeups[1].id).what == "Check prod CI"

    can = await reminder_tools.schedule_wakeup(store, now, {"action": "cancel", "id": wakeups[0].id})
    assert "Cancelled" in can
    assert len(store.wakeups(now)) == 1


@pytest.mark.asyncio
async def test_critic_deterministic_rule_and_llm_fallback():
    from heare.proactive.critic import Critic

    critic = Critic()
    critic.add_rule(lambda items: "Disk almost full!" if any("disk" in str(i).lower() for i in items) else None)
    v1 = await critic.evaluate(["disk usage 98%"])
    assert v1.verdict == "SIGNAL" and v1.kind == "risk" and "Disk" in v1.text

    async def fake_llm(sys_p: str, usr_p: str) -> str:
        return '{"verdict": "SIGNAL", "kind": "context", "text": "Build finished."}'

    critic2 = Critic(llm_call=fake_llm)
    v2 = await critic2.evaluate(["build done"])
    assert v2.verdict == "SIGNAL" and v2.kind == "context"

    async def bad_llm(sys_p: str, usr_p: str) -> str:
        raise RuntimeError("offline")

    critic3 = Critic(llm_call=bad_llm)
    v3 = await critic3.evaluate(["anything"])
    assert v3.verdict == "SILENT"

    async def fake_structured(sys_p: str, usr_p: str, schema: type[LoopVerdictSchema]) -> LoopVerdictSchema:
        return schema(verdict="SIGNAL", kind="urge", text="Structured signal")

    critic4 = Critic(structured_call=fake_structured)
    v4 = await critic4.evaluate(["reminder check"])
    assert v4.verdict == "SIGNAL" and v4.kind == "urge" and v4.text == "Structured signal"


def test_engine_consume_inner_note_pops_buffered_urge(tmp_path: Path):
    store = Intents(tmp_path / "intents.json")
    now = 1_700_000_000.0
    eng = Engine(store, now=lambda: now)
    eng.gate.admit(
        LoopVerdictSchema(verdict="SIGNAL", kind="urge", text="Remember the deploy"),
        based_on_epoch=eng.gate.epoch,
        phase="speaking",
        now=now,
    )
    assert eng.consume_inner_note() == "[inner]\n[urge] Remember the deploy\n[/inner]"
    assert eng.consume_inner_note() == ""
