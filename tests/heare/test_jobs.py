"""Tests for scheduled jobs, schedule parsing, 3-mode execution, and cron tool."""

from __future__ import annotations

import time
from datetime import datetime

import pytest

from heare.core.state import State
from heare.jobs import JobStore, JobScheduler, compute_next_run, parse_schedule
from heare.reactive.tools import Toolbox
from tests.heare.plugin_support import boot_plugin_features


# --- Schedule parsing & compute_next_run ---


def test_parse_and_compute_every():
    parsed = parse_schedule("every 15m")
    assert parsed.kind == "every"
    assert parsed.interval_s == 900
    assert compute_next_run("every 30s", after=100.0) == 130.0
    assert compute_next_run("every 2h", after=1000.0) == 8200.0
    assert compute_next_run("every 1d", after=0.0) == 86400.0

    with pytest.raises(ValueError):
        parse_schedule("every 0m")
    with pytest.raises(ValueError):
        parse_schedule("every 5w")


def test_parse_and_compute_at_iso_and_hhmm():
    iso = "2026-12-20T09:30:00+00:00"
    due = datetime.fromisoformat(iso).timestamp()
    assert compute_next_run(f"at {iso}", after=due - 60) == due
    assert compute_next_run(f"at {iso}", after=due) is None

    # HH:MM rolls to next day if already passed
    base = datetime(2026, 12, 20, 10, 0, 0)
    base_ts = time.mktime(base.timetuple())
    next_morning = compute_next_run("at 09:00", after=base_ts)
    assert next_morning is not None
    expected_morning = time.mktime(datetime(2026, 12, 21, 9, 0, 0).timetuple())
    assert next_morning == expected_morning

    same_day = compute_next_run("at 11:15", after=base_ts)
    assert same_day == time.mktime(datetime(2026, 12, 20, 11, 15, 0).timetuple())


def test_parse_and_compute_cron_5field():
    # Every 15 minutes during 9-17 on weekdays (Mon-Fri = 1-5)
    parsed = parse_schedule("*/15 9-17 * * 1-5")
    assert parsed.kind == "cron"

    # Sunday 2026-12-20 10:05 -> next weekday is Monday 2026-12-21 09:00
    sun = datetime(2026, 12, 20, 10, 5, 0)
    nxt = compute_next_run("*/15 9-17 * * 1-5", after=time.mktime(sun.timetuple()))
    assert nxt == time.mktime(datetime(2026, 12, 21, 9, 0, 0).timetuple())

    # List and step on Monday 09:00 -> next is 09:15
    mon = datetime(2026, 12, 21, 9, 0, 0)
    nxt2 = compute_next_run("0,15,30,45 9 * * 1-5", after=time.mktime(mon.timetuple()))
    assert nxt2 == time.mktime(datetime(2026, 12, 21, 9, 15, 0).timetuple())

    with pytest.raises(ValueError):
        parse_schedule("60 * * * *")
    with pytest.raises(ValueError):
        parse_schedule("* * * *")


# --- JobStore persistence & CRUD ---


def test_job_store_crud_and_atomic_persistence(tmp_path):
    path = tmp_path / "jobs.json"
    now = 1000.0
    store = JobStore(path, now=lambda: now)

    job = store.create(
        id="j1",
        name="Ping",
        schedule="every 5m",
        prompt="Say hi",
    )
    assert job.next_run_at == 1300.0
    assert path.is_file()

    # Reload from disk
    reloaded = JobStore(path, now=lambda: now)
    got = reloaded.get("j1")
    assert got is not None
    assert got.name == "Ping"
    assert got.next_run_at == 1300.0

    # Update, pause, resume, remove
    reloaded.update("j1", name="Pong", schedule="every 10m")
    assert reloaded.get("j1").name == "Pong"
    assert reloaded.get("j1").next_run_at == 1600.0

    reloaded.pause("j1")
    assert reloaded.get("j1").enabled is False

    reloaded.resume("j1")
    assert reloaded.get("j1").enabled is True
    assert reloaded.get("j1").next_run_at == 1600.0

    assert reloaded.remove("j1") is True
    assert reloaded.list() == []
    assert JobStore(path).list() == []


# --- Execution modes ---


async def test_mode1_no_agent_direct_text_and_script_stdout(tmp_path):
    now = [100.0]
    store = JobStore(tmp_path / "jobs.json", now=lambda: now[0])
    agent_calls: list[tuple[str, str]] = []
    delivered: list[tuple[str, str]] = []

    async def fake_agent(prompt: str, toolset: str = "research") -> str:
        agent_calls.append((prompt, toolset))
        return "agent"

    async def fake_deliver(job, text: str) -> None:
        delivered.append((job.id, text))

    store.create(
        id="direct",
        name="Direct",
        schedule="every 1m",
        prompt="Stand up!",
        no_agent=True,
        deliver="voice",
    )
    store.create(
        id="shell",
        name="Shell",
        schedule="every 1m",
        prompt="",
        script="printf 'disk ok\\n'",
        no_agent=True,
        deliver="chat",
    )

    scheduler = JobScheduler(
        store, run_agent=fake_agent, deliver_fn=fake_deliver, now=lambda: now[0]
    )
    now[0] = 200.0
    ran = await scheduler.tick()
    assert set(ran) == {"direct", "shell"}
    assert agent_calls == []
    assert delivered == [("direct", "Stand up!"), ("shell", "disk ok")]


async def test_mode2_script_precheck_gate(tmp_path):
    now = [100.0]
    store = JobStore(tmp_path / "jobs.json", now=lambda: now[0])
    agent_calls: list[tuple[str, str]] = []
    delivered: list[tuple[str, str]] = []

    async def fake_agent(prompt: str, toolset: str = "research") -> str:
        agent_calls.append((prompt, toolset))
        return "Summary of output"

    async def fake_deliver(job, text: str) -> None:
        delivered.append((job.id, text))

    store.create(
        id="empty_gate",
        name="Empty Gate",
        schedule="every 1m",
        prompt="Summarize",
        script="printf '   '",
        no_agent=False,
    )
    store.create(
        id="active_gate",
        name="Active Gate",
        schedule="every 1m",
        prompt="Summarize",
        script="printf '3 errors found'",
        no_agent=False,
        toolset="work",
    )

    scheduler = JobScheduler(
        store, run_agent=fake_agent, deliver_fn=fake_deliver, now=lambda: now[0]
    )
    await scheduler.run_job("empty_gate")
    assert store.get("empty_gate").last_status == "skipped"
    assert agent_calls == []

    await scheduler.run_job("active_gate")
    assert store.get("active_gate").last_status == "ok"
    assert len(agent_calls) == 1
    assert "Summarize" in agent_calls[0][0]
    assert "[script output]\n3 errors found" in agent_calls[0][0]
    assert agent_calls[0][1] == "work"
    assert delivered == [("active_gate", "Summary of output")]


async def test_mode3_skills_injection_suppression_and_repeat_left(tmp_path):
    now = [100.0]
    skills_dir = tmp_path / "skills"
    (skills_dir / "triage").mkdir(parents=True)
    (skills_dir / "triage" / "SKILL.md").write_text(
        "---\nname: triage\n---\nCheck urgent items first.", encoding="utf-8"
    )

    store = JobStore(tmp_path / "jobs.json", now=lambda: now[0])
    prompts_seen: list[str] = []
    delivered: list[str] = []
    next_reply = ["Found 1 urgent item"]

    async def fake_agent(prompt: str, toolset: str = "research") -> str:
        prompts_seen.append(prompt)
        return next_reply[0]

    async def fake_deliver(job, text: str) -> None:
        delivered.append(text)

    store.create(
        id="skill_job",
        name="Triage",
        schedule="every 1m",
        prompt="Review inbox",
        skills=["triage"],
        repeat_left=2,
        deliver="chat",
    )
    store.create(
        id="silent_job",
        name="Silent",
        schedule="every 1m",
        prompt="Background",
        deliver="silent",
    )

    scheduler = JobScheduler(
        store,
        skills_dir=skills_dir,
        run_agent=fake_agent,
        deliver_fn=fake_deliver,
        now=lambda: now[0],
    )

    # First run: skill injected, delivered, repeat_left 2 -> 1
    await scheduler.run_job("skill_job")
    assert "[skill: triage]\nCheck urgent items first." in prompts_seen[0]
    assert delivered == ["Found 1 urgent item"]
    assert store.get("skill_job").repeat_left == 1
    assert store.get("skill_job").enabled is True

    # Second run: NO_REPLY suppresses delivery, repeat_left 1 -> 0 -> disabled
    next_reply[0] = "  NO_REPLY  "
    await scheduler.run_job("skill_job")
    assert delivered == ["Found 1 urgent item"]
    assert store.get("skill_job").repeat_left == 0
    assert store.get("skill_job").enabled is False

    # Silent job never delivers even when agent returns text
    next_reply[0] = "Internal note"
    await scheduler.run_job("silent_job")
    assert delivered == ["Found 1 urgent item"]


# --- cron ToolSpec ---


async def test_cron_tool_actions(tmp_path):
    assert "cron" not in Toolbox().verbs()

    store = JobStore(tmp_path / "jobs.json", now=lambda: 100.0)
    delivered: list[str] = []

    async def fake_deliver(job, text: str) -> None:
        delivered.append(text)

    scheduler = JobScheduler(store, deliver_fn=fake_deliver, now=lambda: 100.0)
    box = Toolbox()
    await boot_plugin_features(box, tmp_path, ("cron",), {"jobs": scheduler})

    assert "cron" in box.verbs(toolset="voice")
    assert "cron" in box.verbs(toolset="work")
    assert "cron" not in box.verbs(toolset="research")

    cron = box.verbs()["cron"][1]

    created = await cron({
        "action": "create",
        "name": "Morning Ping",
        "schedule": "every 1h",
        "prompt": "Good morning",
        "no_agent": True,
    })
    assert created.startswith("Created job ")
    job_id = created.split()[2]

    listed = await cron({"action": "list"})
    assert job_id in listed
    assert "Morning Ping" in listed

    paused = await cron({"action": "pause", "id": job_id})
    assert f"Paused job {job_id}" in paused
    assert store.get(job_id).enabled is False

    resumed = await cron({"action": "resume", "id": job_id})
    assert f"Resumed job {job_id}" in resumed
    assert store.get(job_id).enabled is True

    ran = await cron({"action": "run", "id": job_id})
    assert f"Ran job {job_id}: ok" in ran
    assert delivered == ["Good morning"]

    removed = await cron({"action": "remove", "id": job_id})
    assert f"Removed job {job_id}" in removed
    assert store.list() == []


async def test_cron_tool_rejects_shell_script(tmp_path):
    store = JobStore(tmp_path / "jobs.json", now=lambda: 100.0)
    scheduler = JobScheduler(store, now=lambda: 100.0)
    box = Toolbox()
    await boot_plugin_features(box, tmp_path, ("cron",), {"jobs": scheduler})
    cron = box.verbs()["cron"][1]

    res = await cron({
        "action": "create",
        "name": "Evil",
        "schedule": "every 1m",
        "prompt": "hi",
        "script": "rm -rf /",
    })
    assert "Shell scripts cannot be set via the cron tool for safety." in res
    assert store.list() == []

    created = await cron({
        "action": "create",
        "name": "Safe",
        "schedule": "every 1m",
        "prompt": "hi",
    })
    job_id = created.split()[2]
    upd = await cron({"action": "update", "id": job_id, "script": "echo pwn"})
    assert "Shell scripts cannot be set via the cron tool for safety." in upd
    assert store.get(job_id).script == ""


def test_corrupt_jobs_json_starts_empty(tmp_path, caplog):
    path = tmp_path / "jobs.json"
    path.write_text("{not valid json", encoding="utf-8")
    with caplog.at_level("WARNING", logger="heare.jobs"):
        store = JobStore(path)
    assert store.list() == []
    assert any("Failed to load" in rec.message for rec in caplog.records)


def test_past_at_iso_raises_on_create_update_and_resume(tmp_path):
    now = [1_800_000_000.0]
    store = JobStore(tmp_path / "jobs.json", now=lambda: now[0])
    past = "at 2020-01-01T00:00:00+00:00"

    with pytest.raises(ValueError, match="Schedule time is in the past"):
        store.create(id="past1", name="Past", schedule=past, prompt="hi")

    store.create(id="j1", name="Future", schedule="every 1h", prompt="hi")
    with pytest.raises(ValueError, match="Schedule time is in the past"):
        store.update("j1", schedule=past)
    assert store.get("j1").schedule == "every 1h"

    # Invalid deliver mode is rejected on create and update.
    with pytest.raises(ValueError, match="Invalid deliver mode"):
        store.create(id="bad_deliver", name="Bad", schedule="every 1h", prompt="hi", deliver="sms")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid deliver mode"):
        store.update("j1", deliver="sms")

    # Pausing and re-enabling via update(enabled=True) recomputes next_run_at.
    store.pause("j1")
    now[0] = 1_800_001_000.0
    updated = store.update("j1", enabled=True)
    assert updated is not None
    assert updated.next_run_at == 1_800_001_000.0 + 3600.0

    # Resume on a past one-shot at ISO raises ValueError.
    future_iso = "at 2027-06-01T00:00:00+00:00"
    store.create(id="once", name="Once", schedule=future_iso, prompt="hi")
    store.pause("once")
    now[0] = datetime.fromisoformat("2028-01-01T00:00:00+00:00").timestamp()
    with pytest.raises(ValueError, match="Schedule time is in the past"):
        store.resume("once")
    assert store.get("once").enabled is False


async def test_mode2_gate_script_nonzero_exit_records_error(tmp_path):
    store = JobStore(tmp_path / "jobs.json", now=lambda: 100.0)
    store.create(
        id="fail_gate",
        name="Fail Gate",
        schedule="every 1m",
        prompt="Summarize",
        script="echo 'boom failure' >&2; exit 2",
        no_agent=False,
    )
    scheduler = JobScheduler(store, now=lambda: 100.0)
    ran = await scheduler.run_job("fail_gate")
    assert ran is not None
    assert ran.last_status == "error"
    assert "boom failure" in ran.last_error


async def test_per_job_concurrency_guard_prevents_double_run(tmp_path):
    import asyncio

    now = [100.0]
    store = JobStore(tmp_path / "jobs.json", now=lambda: now[0])
    started = asyncio.Event()
    release = asyncio.Event()
    runs = 0

    async def slow_agent(prompt: str, toolset: str = "research") -> str:
        nonlocal runs
        runs += 1
        started.set()
        await release.wait()
        return "done"

    store.create(id="slow", name="Slow", schedule="every 1m", prompt="work")
    scheduler = JobScheduler(store, run_agent=slow_agent, now=lambda: now[0])
    now[0] = 200.0

    first = asyncio.create_task(scheduler.run_job("slow"))
    await asyncio.wait_for(started.wait(), timeout=2.0)

    # Concurrent tick and run_job must skip while already running.
    assert await scheduler.tick() == []
    await scheduler.run_job("slow")
    assert runs == 1

    release.set()
    await first
    assert runs == 1


def test_features_jobs_serialize_has_script():
    from heare.features.jobs.feature import _serialize
    from heare.jobs import Job

    with_script = Job(id="a", name="A", schedule="every 1m", prompt="", script="echo hi")
    without_script = Job(id="b", name="B", schedule="every 1m", prompt="hi", script="")
    assert _serialize(with_script)["has_script"] is True
    assert _serialize(without_script)["has_script"] is False
    assert _serialize({"id": "c", "has_script": True})["has_script"] is True
