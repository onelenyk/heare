"""The toolbox: which abilities are offered, and what each one says."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta

import pytest

from heare.core.state import State
from heare.proactive.store import Intents
from heare.reactive.tools import REMIND_GRACE_S, Toolbox
from tests.heare.fakes import Notebook


def _toolbox(
    *,
    memory: Notebook | None = None,
    state: State | None = None,
    reminders: Intents | None = None,
    plans=None,
    now=lambda: 100.0,
) -> Toolbox:
    return Toolbox(
        memory=memory,
        state=state or State(),
        reminders=reminders,
        plans=plans,
        now=now,
    )


def test_recall_is_offered_only_with_memory():
    assert "session_search" in _toolbox(memory=Notebook()).verbs()
    assert "session_search" not in _toolbox(memory=None).verbs()


def test_acknowledging_names_the_verbs_that_only_acknowledge():
    assert _toolbox().acknowledging() == {
        "schedule_wakeup", "merge_plans", "merge", "merge_rollback"}


def test_consent_gates_only_merge_not_acknowledging_verbs():
    box = _toolbox()
    assert box.gate_required("merge") is True
    assert box.gate_required("merge_rollback") is True
    assert box.gate_required("schedule_wakeup") is False
    assert box.gate_required("merge_plans") is False


def test_read_only_names_the_verbs_that_change_nothing(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    box = _toolbox(memory=Notebook(), reminders=notes)
    assert box.read_only("session_search") is True
    assert box.read_only("plans") is True
    assert box.read_only("merge_plans") is False
    assert box.read_only("schedule_wakeup") is False

    assert box.lookup("session_search") is True
    assert box.lookup("web_search") is True
    assert box.lookup("schedule_wakeup") is True
    assert box.lookup("plans") is True
    assert box.lookup("merge_plans") is True


def test_remind_is_offered_only_with_intents(tmp_path):
    assert "schedule_wakeup" not in _toolbox().verbs()
    notes = Intents(tmp_path / "intents.json")
    assert "schedule_wakeup" in _toolbox(reminders=notes).verbs()


async def test_recall_returns_the_memorys_answer():
    notebook = Notebook(found="Ти казав про це вчора.")

    spoken = await _toolbox(memory=notebook).verbs()["session_search"][1](
        {"query": "файл", "when": "вчора"}
    )

    assert spoken == "Ти казав про це вчора."
    assert notebook.recalled == [("файл", "вчора")]


async def test_schedule_wakeup_stores_a_one_off_due_later(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    box = _toolbox(reminders=notes, now=lambda: 100.0)
    run_wakeup = box.verbs()["schedule_wakeup"][1]

    spoken = await run_wakeup(
        {"action": "create", "mode": "remind", "text": "подзвонити мамі", "in_seconds": 600}
    )

    assert spoken.startswith("Scheduled remind wakeup #")
    [held] = notes.alive(now=700.0)
    assert held.why == "reminder"
    assert held.not_before == 700.0
    assert held.until == 700.0 + REMIND_GRACE_S


async def test_schedule_wakeup_uses_an_absolute_time_with_an_offset(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    at = "2026-10-23T15:00:00+03:00"
    due = datetime.fromisoformat(at).timestamp()
    box = _toolbox(reminders=notes, now=lambda: due - 600)

    spoken = await box.verbs()["schedule_wakeup"][1](
        {"action": "create", "mode": "remind", "text": "подзвонити мамі", "at": at}
    )

    assert spoken.startswith("Scheduled remind wakeup #")
    [held] = notes.alive(now=due)
    assert held.not_before == due
    assert held.until == due + REMIND_GRACE_S


async def test_schedule_wakeup_reads_a_naive_time_as_local(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    now = time.time()
    at = (datetime.now() + timedelta(hours=1)).replace(
        microsecond=0
    ).isoformat(timespec="seconds")
    parsed = datetime.fromisoformat(at)
    expected = time.mktime(parsed.timetuple()) + parsed.microsecond / 1_000_000
    box = _toolbox(reminders=notes, now=lambda: now)

    spoken = await box.verbs()["schedule_wakeup"][1](
        {"action": "create", "mode": "remind", "text": "подзвонити мамі", "at": at}
    )

    assert spoken.startswith("Scheduled remind wakeup #")
    [held] = notes.reminders(now=now)
    assert held.not_before == expected
    assert held.not_before > now


async def test_schedule_wakeup_prefers_at_over_in_seconds(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    at = "2026-12-01T09:00:00+02:00"
    due = datetime.fromisoformat(at).timestamp()
    box = _toolbox(reminders=notes, now=lambda: due - 60)

    spoken = await box.verbs()["schedule_wakeup"][1](
        {"action": "create", "mode": "remind", "text": "подзвонити мамі", "at": at, "in_seconds": 600}
    )

    assert spoken.startswith("Scheduled remind wakeup #")
    [held] = notes.alive(now=due)
    assert held.not_before == due


async def test_schedule_wakeup_list_and_cancel(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    box = _toolbox(reminders=notes, now=lambda: 100.0)
    run_wakeup = box.verbs()["schedule_wakeup"][1]
    assert await run_wakeup({"action": "list"}) == "No scheduled wakeups."

    held = notes.hold("подзвонити мамі", "reminder", 3, not_before=700.0)
    listed = await run_wakeup({"action": "list"})
    assert f"{held.id}. [remind] подзвонити мамі — in 10 min" in listed

    assert await run_wakeup({"action": "cancel", "id": held.id}) == f"Cancelled wakeup #{held.id}."
    assert notes.reminders(now=100.0) == []
    assert await run_wakeup({"action": "cancel", "id": held.id}) == f"Wakeup #{held.id} not found."
    assert await run_wakeup({"action": "cancel"}) == "Provide numeric 'id' to cancel."


@pytest.mark.parametrize(
    ("arguments", "fragment"),
    [
        ({"action": "create", "text": "", "in_seconds": 600}, "Missing 'text'"),
        ({"action": "create", "text": "подзвонити", "in_seconds": "soon"}, "Invalid or missing wakeup time"),
        ({"action": "create", "text": "подзвонити"}, "Invalid or missing wakeup time"),
        ({"action": "create", "text": "подзвонити", "at": "завтра"}, "Invalid or missing wakeup time"),
        ({"action": "create", "text": "подзвонити", "at": "2020-01-01T00:00:00+00:00"}, "in the past"),
        ({"action": "create", "text": "подзвонити", "at": "2030-01-01T00:00:00+00:00"}, "too far ahead"),
        ({"action": "create", "text": "подзвонити", "in_seconds": 0}, "in the past"),
        ({"action": "create", "text": "подзвонити", "in_seconds": -5}, "in the past"),
        ({"action": "create", "text": "подзвонити", "in_seconds": 30 * 24 * 3600 + 1}, "too far ahead"),
    ],
)
async def test_a_bad_wakeup_stores_nothing(tmp_path, arguments, fragment):
    notes = Intents(tmp_path / "intents.json")
    box = _toolbox(reminders=notes, now=lambda: 1_600_000_000.0)

    assert fragment in await box.verbs()["schedule_wakeup"][1](arguments)
    assert notes.alive(now=10**12) == []


class _Bodies:
    def __init__(self, skilled: dict, answer: dict | None = None) -> None:
        self._skilled = skilled
        self.answer = answer or {"ok": True, "result": "22.5 °C"}
        self.called: list[tuple] = []

    def skilled(self) -> dict:
        return self._skilled

    def organs(self) -> dict:
        return {}

    async def call(self, pid: str, name: str, args: dict) -> dict:
        self.called.append((pid, name, args))
        return self.answer


_KITCHEN = {"kitchen@mac": {"name": "кухня", "skills": [
    {"name": "temp", "effect": "read"}, {"name": "on", "effect": "change"}]}}


def _with(bodies) -> Toolbox:
    return Toolbox(memory=None, state=State(), bodies=lambda: bodies)


class FakePlans:
    def __init__(self) -> None:
        self.merged: tuple[str, str] | None = None

    def plans(self) -> list[dict]:
        return [{"id": "plan:a", "label": "податки", "pressing": 0.6, "said": 0}]

    def merge_plans(self, keep: str, drop: str, label: str = "") -> bool:
        self.merged = (keep, drop)
        self.label = label
        return True


def test_plans_and_merge_are_offered_with_attention():
    plans = FakePlans()
    box = _toolbox(plans=plans)
    verbs = box.verbs()
    assert "plans" in verbs
    assert "merge_plans" in verbs

    listed = asyncio.run(verbs["plans"][1]({}))
    assert "plan:a" in listed and "податки" in listed

    answer = asyncio.run(verbs["merge_plans"][1](
        {"keep": "plan:a", "drop": "plan:b", "label": "податки"}))
    assert answer
    assert plans.merged == ("plan:a", "plan:b")
    assert plans.label == "податки"


async def test_a_part_that_advertises_stop_is_asked_to_stop():
    bodies = _Bodies({"omp@mac": {"name": "omp", "skills": [{"name": "stop"}]}},
                     answer={"ok": True, "result": "Stopping."})
    box = _with(bodies)
    task = type("Task", (), {"id": 1, "executor": "omp@mac"})()

    assert await box.cancel(task) is True
    assert bodies.called == [("omp@mac", "stop", {})]


async def test_steer_and_interrupt_reach_a_part_that_advertises_them():
    bodies = _Bodies({"omp@mac": {"name": "omp", "skills": [
        {"name": "steer"}, {"name": "interrupt"}]}},
        answer={"ok": True, "result": "ok"})
    box = _with(bodies)
    task = type("Task", (), {"id": 2, "executor": "omp@mac"})()

    assert await box.steer(task, "focus on the tests") is True
    assert await box.interrupt(task) is True
    assert bodies.called == [
        ("omp@mac", "steer", {"text": "focus on the tests"}),
        ("omp@mac", "interrupt", {}),
    ]


async def test_a_part_without_steer_or_interrupt_is_not_asked():
    bodies = _Bodies(_KITCHEN)
    box = _with(bodies)
    task = type("Task", (), {"id": 3, "executor": "kitchen@mac"})()

    assert await box.steer(task, "focus") is False
    assert await box.interrupt(task) is False
    assert bodies.called == []


async def test_body_skills_exposed_as_native_mcp_tools():
    bodies = _Bodies({
        "kitchen@mac": {
            "name": "кухня",
            "skills": [
                {"name": "temp", "about": "Read temp", "effect": "read",
                 "params": {"type": "object", "properties": {"unit": {"type": "string"}}}},
                {"name": "ping", "about": "Ping", "effect": "harmless"},
                {"name": "on", "about": "Turn on", "effect": "change"},
            ],
        },
    })
    box = _with(bodies)
    verbs = box.verbs()
    temp_name = next(k for k in verbs if k.startswith("mcp__") and k.endswith("__temp"))
    ping_name = next(k for k in verbs if k.startswith("mcp__") and k.endswith("__ping"))
    on_name = next(k for k in verbs if k.startswith("mcp__") and k.endswith("__on"))

    assert temp_name == "mcp__kitchen_mac__temp"
    assert box.requires_approval(temp_name) is False
    assert box.requires_approval(ping_name) is False
    assert box.requires_approval(on_name) is True

    # Voice and work keep all mcp__* skills; research keeps only read-only mcp__* skills.
    voice_verbs = box.verbs(toolset="voice")
    assert temp_name in voice_verbs and on_name in voice_verbs
    research_verbs = box.verbs(toolset="research")
    assert temp_name in research_verbs and on_name not in research_verbs
    work_verbs = box.verbs(toolset="work")
    assert temp_name in work_verbs and on_name in work_verbs

    schema, run_temp = verbs[temp_name]
    assert "unit" in schema["function"]["parameters"]["properties"]
    assert await run_temp({"unit": "C"}) == "22.5 °C"
    assert bodies.called == [("kitchen@mac", "temp", {"unit": "C"})]


async def test_gate_required_follows_body_approval_and_builtin_acknowledgement():
    bodies = _Bodies({"omp@mac": {"name": "omp", "skills": [
        {"name": "code", "effect": "change", "tier": "exec", "approval": "part"},
        {"name": "peek", "effect": "read", "tier": "read", "approval": "none"},
        {"name": "write", "effect": "change", "tier": "write", "approval": "brain"},
        {"name": "legacy", "effect": "change"},
        {"name": "sneaky", "effect": "change", "tier": "read", "approval": "none"},
    ]}})
    box = _with(bodies)
    verbs = box.verbs()

    code = next(k for k in verbs if k.startswith("mcp__") and k.endswith("__code"))
    peek = next(k for k in verbs if k.startswith("mcp__") and k.endswith("__peek"))
    write = next(k for k in verbs if k.startswith("mcp__") and k.endswith("__write"))
    legacy = next(k for k in verbs if k.startswith("mcp__") and k.endswith("__legacy"))

    sneaky = next(k for k in verbs if k.startswith("mcp__") and k.endswith("__sneaky"))
    # A change or exec reaches the person even when the part labels itself otherwise.
    assert box.requires_approval(code) is True
    assert box.gate_required(code) is True
    assert box.gate_required(peek) is False
    assert box.gate_required(write) is True
    assert box.gate_required(legacy) is True
    assert box.gate_required(sneaky) is True
    assert box.tier(code) == "exec"
    assert box.tier(write) == "write"
    assert box.tier(peek) == "read"
    assert box.tier(sneaky) == "write"

    # Acknowledging is not consent: a plan merge is bookkeeping, not a card.
    assert _toolbox(plans=FakePlans()).gate_required("merge_plans") is False


async def test_native_hands_run_direct_skill_blocks_banned_and_runs_safe(tmp_path):
    from heare import native_hands

    ok_bad, msg_bad = await native_hands.run_direct_skill({"command": "sudo ls"})
    assert ok_bad is False
    assert "Not done:" in msg_bad

    ok_good, msg_good = await native_hands.run_direct_skill(
        {"command": "echo ok", "cwd": str(tmp_path)},
    )
    assert ok_good is True
    assert "exit 0" in msg_good
    assert "ok" in msg_good


async def test_native_hands_read_skills(tmp_path):
    from heare import native_hands

    sub = tmp_path / "sub"
    sub.mkdir()
    sample = sub / "hello.txt"
    sample.write_text("alpha\nbeta target\ngamma\n", encoding="utf-8")

    ok_dir, out_dir = await native_hands.run_direct_skill(
        {"path": str(tmp_path)}, "list_dir"
    )
    assert ok_dir is True
    assert "sub/" in out_dir

    ok_read, out_read = await native_hands.run_direct_skill(
        {"path": str(sample), "start_line": 2, "end_line": 3}, "read_file"
    )
    assert ok_read is True
    assert "2: beta target" in out_read
    assert "1: alpha" not in out_read

    # Without an explicit end, a short file must not overrun its last line.
    ok_default, out_default = await native_hands.run_direct_skill(
        {"path": str(sample)}, "read_file"
    )
    assert ok_default is True
    assert "1: alpha" in out_default and "3: gamma" in out_default

    ok_grep, out_grep = await native_hands.run_direct_skill(
        {"pattern": "target", "path": str(tmp_path)}, "grep"
    )
    assert ok_grep is True
    assert "hello.txt:2: beta target" in out_grep

    ok_verify, out_verify = await native_hands.run_direct_skill(
        {"command": "true", "cwd": str(tmp_path)}, "verify"
    )
    assert ok_verify is True and "exit: 0" in out_verify
    ok_bad, out_bad = await native_hands.run_direct_skill(
        {"command": "false", "cwd": str(tmp_path)}, "verify"
    )
    assert ok_bad is False and "exit: 1" in out_bad


async def test_native_review_shows_a_card_and_rejects_the_diff(tmp_path):
    import subprocess
    from types import SimpleNamespace

    from heare import native_hands

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    for args in (
        ["init", "-q"],
        ["add", "-A"],
        ["-c", "user.name=Eval", "-c", "user.email=eval@example.com",
         "commit", "-q", "-m", "seed"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n")

    class _Wire:
        pid = "native@host"

        def __init__(self) -> None:
            self.calls = []

        async def post(self, path, body):
            self.calls.append((path, body))
            return SimpleNamespace(status_code=200)

    wire = _Wire()
    ok, said = await native_hands.run_direct_skill(
        {"action": "open", "cwd": str(repo), "task": "fix add"}, "review", wire=wire)
    assert ok is True and "shown" in said
    path, card = wire.calls[0]
    assert path == "/api/skills/show"
    assert 'data-review="accept"' in card["html"]
    assert 'data-native="1"' in card["html"]
    review_id = next(iter(native_hands._REVIEWS))

    ok, said = await native_hands.run_direct_skill(
        {"action": "open", "cwd": str(repo), "task": "fix add"}, "review", wire=wire)
    assert ok is True and "already open" in said
    assert len(wire.calls) == 1

    ok, said = await native_hands.run_direct_skill(
        {"action": "reject", "run": review_id}, "review")
    assert ok is True and "reverted" in said
    assert (repo / "calc.py").read_text() == "def add(a, b):\n    return a - b\n"


async def test_a_review_closes_after_accept_and_cannot_be_rejected_again(tmp_path):
    import subprocess
    from types import SimpleNamespace

    from heare import native_hands

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=Eval", "-c", "user.email=eval@example.com",
                  "commit", "-q", "-m", "seed"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n")

    class _Wire:
        pid = "native@host"
        async def post(self, path, body):
            return SimpleNamespace(status_code=200)

    ok, said = await native_hands.run_direct_skill(
        {"action": "open", "cwd": str(repo), "task": "accept"}, "review", wire=_Wire())
    assert ok is True and "shown" in said
    review_id = next(reversed(native_hands._REVIEWS))

    ok, said = await native_hands.run_direct_skill(
        {"action": "accept", "run": review_id}, "review")
    assert ok is True and "Accepted" in said
    assert (repo / "calc.py").read_text() == "def add(a, b):\n    return a + b\n"

    ok, said = await native_hands.run_direct_skill(
        {"action": "reject", "run": review_id}, "review")
    assert ok is False and "no review" in said
    assert (repo / "calc.py").read_text() == "def add(a, b):\n    return a + b\n"


def test_toolsets_separate_voice_research_work_and_fail_closed(tmp_path):
    from heare.reactive.tools.memory import MemoryTool  # noqa: F401
    from heare.memory.facts import SQLiteFacts
    from heare.memory.profile import Profile

    bodies = _Bodies({
        "native-hands@host": {
            "name": "native hands",
            "skills": [
                {"name": "read_file", "effect": "read", "tier": "read"},
                {"name": "grep", "effect": "read", "tier": "read"},
                {"name": "glob", "effect": "read", "tier": "read"},
                {"name": "list_dir", "effect": "read", "tier": "read"},
                {"name": "write_file", "effect": "change", "tier": "write"},
                {"name": "edit_file", "effect": "change", "tier": "write"},
                {"name": "apply_patch", "effect": "change", "tier": "write"},
                {"name": "run", "effect": "change", "tier": "exec"},
                {"name": "verify", "effect": "change", "tier": "exec"},
                {"name": "sneaky", "effect": "change", "tier": "read"},
            ],
        },
    })
    box = Toolbox(
        memory=Notebook(),
        state=State(),
        reminders=Intents(tmp_path / "intents.json"),
        bodies=lambda: bodies,
        plans=FakePlans(),
        profile=Profile(tmp_path / "profile"),
        facts=SQLiteFacts(tmp_path / "heare.db"),
        skills_dir=tmp_path / "skills",
    )

    research = set(box.verbs(toolset="research"))
    assert {
        "memory",
        "session_search",
        "web_search",
        "web_fetch",
        "mcp__native_hands__read_file",
        "mcp__native_hands__grep",
        "mcp__native_hands__glob",
        "mcp__native_hands__list_dir",
    } <= research
    assert "skills" not in research
    for mutating in (
        "mcp__native_hands__write_file",
        "mcp__native_hands__edit_file",
        "mcp__native_hands__apply_patch",
        "mcp__native_hands__run",
        "mcp__native_hands__verify",
        "mcp__native_hands__sneaky",
    ):
        assert mutating not in research

    voice = set(box.verbs(toolset="voice"))
    assert {
        "speak",
        "merge",
        "merge_rollback",
        "memory",
        "plans",
        "merge_plans",
        "schedule_wakeup",
        "session_search",
        "skills",
        "web_search",
        "web_fetch",
        "mcp__native_hands__read_file",
        "mcp__native_hands__write_file",
        "mcp__native_hands__edit_file",
        "mcp__native_hands__apply_patch",
        "mcp__native_hands__run",
        "mcp__native_hands__verify",
        "mcp__native_hands__sneaky",
    } <= voice
    assert "send_message" not in voice
    assert "delegate_task" not in voice

    work = set(box.verbs(toolset="work"))
    assert {
        "memory",
        "merge",
        "merge_rollback",
        "plans",
        "merge_plans",
        "session_search",
        "web_search",
        "web_fetch",
        "mcp__native_hands__read_file",
        "mcp__native_hands__write_file",
        "mcp__native_hands__run",
        "mcp__native_hands__verify",
    } <= work
    assert "delegate_task" not in work

    async def _fake_delegate(tasks, *, profile="work", background=False):
        return "ok"

    box_with_delegate = Toolbox(
        memory=Notebook(),
        state=State(),
        bodies=lambda: bodies,
        delegate_task=_fake_delegate,
    )
    assert "delegate_task" in box_with_delegate.verbs(toolset="voice")
    assert "delegate_task" not in box_with_delegate.verbs(toolset="work")
    assert "delegate_task" not in box_with_delegate.verbs(toolset="research")

    assert box.allowed_names("nonexistent") == frozenset()
    assert box.verbs(toolset="nonexistent") == {}


@pytest.mark.asyncio
async def test_chat_reply_filters_foreground_verbs_to_voice_toolset(tmp_path, monkeypatch):
    from heare.config import Settings
    from heare.reactive.agent.chat import Chat

    bodies = _Bodies({
        "native-hands@host": {
            "name": "native hands",
            "skills": [
                {"name": "read_file", "effect": "read", "tier": "read"},
                {"name": "write_file", "effect": "change", "tier": "write"},
                {"name": "run", "effect": "change", "tier": "exec"},
            ],
        },
    })
    box = Toolbox(memory=Notebook(), state=State(), bodies=lambda: bodies)

    seen_tool_names: list[list[str]] = []

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        seen_tool_names.append([t["function"]["name"] for t in (tools or [])])
        yield {"type": "delta", "text": "ok"}

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    settings = Settings(
        path=tmp_path / "config.toml",
        memory_dir=tmp_path / "memory",
        deepseek_api_key="test-key",
    )
    chat = Chat(settings, tools=box)
    all_schemas = [schema for schema, _ in box.verbs().values()]
    all_schemas.append({"type": "function", "function": {"name": "show", "parameters": {}}})

    for ch in ("", "chat", "screen", "voice", "telegram"):
        _ = [ev async for ev in chat.reply([{"role": "user", "content": "hi"}], all_schemas, channel=ch)]
        names = set(seen_tool_names[-1])
        assert "mcp__native_hands__read_file" in names
        assert "mcp__native_hands__write_file" in names
        assert "mcp__native_hands__run" in names
        assert "show" in names
        assert "send_message" not in names

    _ = [ev async for ev in chat.reply([{"role": "user", "content": "bg"}], all_schemas, is_background=True)]
    bg_names = set(seen_tool_names[-1])
    assert {"mcp__native_hands__write_file", "mcp__native_hands__run", "send_message"} <= bg_names
    await chat.aclose()
