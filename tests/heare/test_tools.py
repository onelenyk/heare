"""The toolbox: which abilities are offered, and what each one says."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta

import pytest

from heare.core.forms import Task
from heare.core.state import State
from heare.proactive.store import Intents
from heare.reactive.agent.language import uk
from heare.reactive.tools import REMIND_GRACE_S, Toolbox
from tests.heare.fakes import Notebook


def _toolbox(
    *,
    memory: Notebook | None = None,
    state: State | None = None,
    has_executors: bool = True,
    stop=lambda: 0,
    delegate=None,
    undo=None,
    plan=None,
    recent=None,
    continue_work=None,
    hands=lambda: [],
    reminders: Intents | None = None,
    plans=None,
    now=lambda: 100.0,
) -> Toolbox:
    return Toolbox(
        memory=memory,
        state=state or State(),
        delegate=delegate or (lambda request, follows=False, hand="": Task(1, request, "")),
        stop=stop,
        undo=undo,
        plan=plan,
        recent=recent,
        continue_work=continue_work,
        hands=hands,
        words=uk,
        has_executors=lambda: has_executors,
        reminders=reminders,
        plans=plans,
        now=now,
    )


def test_recall_is_offered_only_with_memory():
    assert "session_search" in _toolbox(memory=Notebook()).verbs()
    assert "session_search" not in _toolbox(memory=None).verbs()


def test_delegate_is_offered_only_with_executors():
    assert "delegate" in _toolbox(has_executors=True).verbs()
    assert "delegate" not in _toolbox(has_executors=False).verbs()


def test_undo_is_offered_only_with_hands_to_ask():
    told: list[str] = []
    with_undo = _toolbox(undo=lambda hand: told.append(hand) or Task(1, "undo", ""))
    assert "undo" in with_undo.verbs()
    assert "undo" not in _toolbox(has_executors=False, undo=with_undo._undo).verbs()


async def test_undo_asks_the_only_hands():
    told: list[str] = []
    box = _toolbox(
        undo=lambda hand: told.append(hand) or Task(1, "undo", ""),
        hands=lambda: [("opencode@mac", "opencode", "mac", "код")])

    spoken = await box._run_undo({})

    assert spoken == "Попросив руки повернути як було."
    assert told == ["opencode@mac"]


async def test_undo_with_several_hands_asks_which_one():
    told: list[str] = []
    box = _toolbox(
        undo=lambda hand: told.append(hand) or Task(1, "undo", ""),
        hands=lambda: [("a@mac", "a", "mac", "код"), ("b@pc", "b", "pc", "термінал")])

    spoken = await box._run_undo({})

    assert spoken == "Які руки? код (a@mac), термінал (b@pc)."
    assert told == []


async def test_undo_for_hands_that_are_not_here_says_so():
    told: list[str] = []
    box = _toolbox(
        undo=lambda hand: told.append(hand) or Task(1, "undo", ""),
        hands=lambda: [("a@mac", "a", "mac", "код")])

    assert await box._run_undo({"hand": "b@pc"}) == "Немає таких рук: b@pc."
    assert told == []


def test_plan_is_offered_only_with_hands_to_ask():
    box = _toolbox(plan=lambda request, hand: Task(1, request, ""))
    assert "plan" in box.verbs()
    assert "plan" not in _toolbox(has_executors=False, plan=box._plan).verbs()


async def test_plan_asks_the_hands_with_the_task_as_said():
    told: list[tuple[str, str]] = []
    box = _toolbox(
        plan=lambda request, hand: told.append((request, hand)) or Task(1, request, ""),
        hands=lambda: [("opencode@mac", "opencode", "mac", "код")])

    spoken = await box._run_plan({"task": "перейменувати теку"})

    assert spoken == "Попросив руки скласти план."
    assert told == [("перейменувати теку", "opencode@mac")]


async def test_plan_without_a_task_is_refused():
    told: list[str] = []
    box = _toolbox(
        plan=lambda request, hand: told.append(request) or Task(1, request, ""),
        hands=lambda: [("a@mac", "a", "mac", "код")])

    assert await box._run_plan({}) == "Нічого планувати: завдання порожнє."
    assert told == []


def test_the_session_tools_are_offered_only_with_hands():
    box = _toolbox(
        recent=lambda hand: Task(1, "recent", ""),
        continue_work=lambda request, session, hand, fork: Task(1, request, ""),
    )
    assert {"recent_work", "continue_work"} <= set(box.verbs())
    bare = _toolbox(has_executors=False, recent=box._recent,
                    continue_work=box._continue)
    assert "recent_work" not in bare.verbs()
    assert "continue_work" not in bare.verbs()


async def test_recent_work_asks_the_only_hands():
    told: list[str] = []
    box = _toolbox(
        recent=lambda hand: told.append(hand) or Task(1, "recent", ""),
        hands=lambda: [("a@mac", "a", "mac", "код")])

    assert await box._run_recent({}) == "Попросив руки розповісти, що робилося останнім часом."
    assert told == ["a@mac"]


async def test_continuing_names_the_session_and_asks_for_a_fork():
    told: list[tuple] = []
    box = _toolbox(
        continue_work=lambda request, session, hand, fork: (
            told.append((request, session, hand, fork)) or Task(1, request, "")),
        hands=lambda: [("a@mac", "a", "mac", "код")])

    spoken = await box._run_continue(
        {"task": "додай тести", "session": "ses_1", "fork": True})

    assert spoken == "Попросив руки продовжити її."
    assert told == [("додай тести", "ses_1", "a@mac", True)]


async def test_continuing_without_a_session_asks_which_work():
    told: list[str] = []
    box = _toolbox(
        continue_work=lambda request, session, hand, fork: (
            told.append(session) or Task(1, request, "")),
        hands=lambda: [("a@mac", "a", "mac", "код")])

    assert await box._run_continue({"task": "додай тести"}) == (
        "Яку саме справу? Спершу спитай руки, що робилося останнім часом.")
    assert told == []


def test_stop_work_is_offered_only_with_a_running_task():
    running = State()
    running.tasks[1] = Task(1, "відкрий файл", "worker")
    done = State()
    done.tasks[1] = Task(1, "відкрий файл", "worker", status="done")

    assert "stop_work" in _toolbox(state=running).verbs()
    assert "stop_work" not in _toolbox(state=done).verbs()


def test_acknowledging_names_the_verbs_that_only_acknowledge():
    assert _toolbox().acknowledging() == {
        "delegate", "undo", "plan", "recent_work", "continue_work",
        "stop_work", "schedule_wakeup", "merge_plans",
    }


def test_read_only_names_the_verbs_that_change_nothing(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    box = _toolbox(memory=Notebook(), reminders=notes)
    assert box.read_only("session_search") is True
    assert box.read_only("plans") is True
    assert box.read_only("merge_plans") is False
    assert box.read_only("delegate") is False
    assert box.read_only("schedule_wakeup") is False

    assert box.lookup("session_search") is True
    assert box.lookup("read_body") is True
    assert box.lookup("canvas_view") is False
    assert box.lookup("schedule_wakeup") is True
    assert box.lookup("plans") is True
    assert box.lookup("merge_plans") is True
    assert box.lookup("delegate") is False
    assert box.lookup("stop_work") is False


def test_remind_is_offered_only_with_intents(tmp_path):
    assert "schedule_wakeup" not in _toolbox().verbs()
    notes = Intents(tmp_path / "intents.json")
    assert "schedule_wakeup" in _toolbox(reminders=notes).verbs()


def test_reminder_management_is_offered_only_with_intents(tmp_path):
    assert "schedule_wakeup" not in _toolbox().verbs()
    notes = Intents(tmp_path / "intents.json")
    assert "schedule_wakeup" in _toolbox(reminders=notes).verbs()


async def test_recall_returns_the_memorys_answer():
    notebook = Notebook(found="Ти казав про це вчора.")

    spoken = await _toolbox(memory=notebook)._run_session_search(
        {"query": "файл", "when": "вчора"}
    )

    assert spoken == "Ти казав про це вчора."
    assert notebook.recalled == [("файл", "вчора")]


async def test_delegate_calls_the_callback_and_acknowledges():
    asked: list[str] = []

    spoken = await _toolbox(
        delegate=lambda request, follows=False, hand="": (
            asked.append(request) or Task(1, request, ""))
    )._run_delegate({"task": "перевір пошту"})

    assert spoken == "Handed over: the work has started."
    assert asked == ["перевір пошту"]


async def test_delegate_passes_on_whether_the_work_goes_on_from_the_last():
    asked: list[tuple[str, bool]] = []
    box = _toolbox(delegate=lambda request, follows=False, hand="": (
        asked.append((request, follows)) or Task(1, request, "")))

    await box._run_delegate({"task": "видали його", "continues": True})
    await box._run_delegate({"task": "список покупок"})
    await box._run_delegate({"task": "ще щось", "continues": "так"})

    assert asked == [("видали його", True), ("список покупок", False),
                     ("ще щось", False)]


async def test_a_duplicate_running_request_is_not_started_again():
    asked: list[str] = []
    state = State()
    state.tasks[1] = Task(1, "відкрий файл", "worker")
    box = _toolbox(
        state=state,
        delegate=lambda request, follows=False, hand="": (
            asked.append(request) or Task(2, request, "")),
    )

    spoken = await box._run_delegate({"task": "Відкрий файл"})

    assert spoken == "That is already under way."
    assert asked == []


async def test_the_same_request_on_another_hand_is_a_new_task():
    asked: list[str] = []
    state = State()
    state.tasks[1] = Task(1, "відкрий файл", "worker", hand="")
    box = _toolbox(
        state=state,
        delegate=lambda request, follows=False, hand="": (
            asked.append(request) or Task(2, request, "")),
    )

    spoken = await box._run_delegate({"task": "Відкрий файл", "hand": "worker@mac"})

    assert spoken == "Handed over: the work has started."
    assert asked == ["Відкрий файл"]


async def test_stop_work_reports_what_it_stopped():
    assert await _toolbox(stop=lambda: 2)._run_stop({}) == "Зупинив."
    assert await _toolbox(stop=lambda: 0)._run_stop({}) == "Нічого не було запущено."


async def test_remind_stores_a_one_off_due_later(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    box = _toolbox(reminders=notes, now=lambda: 100.0)

    spoken = await box._run_remind(
        {"text": "подзвонити мамі", "in_seconds": 600}
    )

    assert spoken == "The reminder is set."
    [held] = notes.alive(now=700.0)
    assert held.why == "reminder"
    assert held.not_before == 700.0
    assert held.until == 700.0 + REMIND_GRACE_S


async def test_remind_uses_an_absolute_time_with_an_offset(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    at = "2026-10-23T15:00:00+03:00"
    due = datetime.fromisoformat(at).timestamp()
    box = _toolbox(reminders=notes, now=lambda: due - 600)

    spoken = await box._run_remind({"text": "подзвонити мамі", "at": at})

    assert spoken == "The reminder is set."
    [held] = notes.alive(now=due)
    assert held.not_before == due
    assert held.until == due + REMIND_GRACE_S


async def test_remind_reads_a_naive_time_as_local(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    now = time.time()
    at = (datetime.now() + timedelta(hours=1)).replace(
        microsecond=0
    ).isoformat(timespec="seconds")
    parsed = datetime.fromisoformat(at)
    expected = time.mktime(parsed.timetuple()) + parsed.microsecond / 1_000_000
    box = _toolbox(reminders=notes, now=lambda: now)

    spoken = await box._run_remind({"text": "подзвонити мамі", "at": at})

    assert spoken == "The reminder is set."
    [held] = notes.reminders(now=now)
    assert held.not_before == expected
    assert held.not_before > now


async def test_remind_prefers_at_over_in_seconds(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    at = "2026-12-01T09:00:00+02:00"
    due = datetime.fromisoformat(at).timestamp()
    box = _toolbox(reminders=notes, now=lambda: due - 60)

    spoken = await box._run_remind(
        {"text": "подзвонити мамі", "at": at, "in_seconds": 600}
    )

    assert spoken == "The reminder is set."
    [held] = notes.alive(now=due)
    assert held.not_before == due


async def test_a_past_at_stores_nothing(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    box = _toolbox(reminders=notes, now=lambda: 1_600_000_000.0)

    spoken = await box._run_remind(
        {"text": "подзвонити мамі", "at": "2020-01-01T00:00:00+00:00"}
    )

    assert spoken == "Це вже минуло."
    assert notes.reminders(now=0.0) == []


async def test_an_invalid_at_stores_nothing(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    box = _toolbox(reminders=notes, now=lambda: 100.0)

    spoken = await box._run_remind({"text": "подзвонити мамі", "at": "завтра"})

    assert spoken == "Скажи, коли нагадати."
    assert notes.reminders(now=0.0) == []


async def test_list_reminders_is_empty_when_nothing_is_held(tmp_path):
    box = _toolbox(reminders=Intents(tmp_path / "intents.json"))

    assert await box._run_list_reminders({}) == "No reminders."


async def test_list_reminders_shows_ids_text_and_when(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    untimed = notes.hold("згадати все", "reminder", 3)
    due = notes.hold("випити воду", "reminder", 3, not_before=50.0)
    future = notes.hold("подзвонити мамі", "reminder", 3, not_before=700.0)
    box = _toolbox(reminders=notes, now=lambda: 100.0)

    assert await box._run_list_reminders({}) == (
        "Reminders:\n"
        f"{untimed.id}. згадати все — no time\n"
        f"{due.id}. випити воду — due now\n"
        f"{future.id}. подзвонити мамі — in 10 min"
    )


async def test_cancel_reminder_removes_it_and_reports_missing(tmp_path):
    notes = Intents(tmp_path / "intents.json")
    held = notes.hold("подзвонити мамі", "reminder", 3, not_before=700.0)
    box = _toolbox(reminders=notes, now=lambda: 100.0)

    assert await box._run_cancel_reminder({"id": held.id}) == "Скасував."
    assert notes.reminders(now=100.0) == []
    assert await box._run_cancel_reminder({"id": held.id}) == (
        "Не знайшов такого нагадування."
    )
    assert await box._run_cancel_reminder({}) == "Скажи, яке нагадування скасувати."
    assert await box._run_cancel_reminder({"id": "скоро"}) == (
        "Скажи, яке нагадування скасувати."
    )


@pytest.mark.parametrize(
    ("arguments", "spoken"),
    [
        ({"text": "", "in_seconds": 600}, "Що саме нагадати?"),
        ({"text": "подзвонити", "in_seconds": "soon"}, "Скажи, коли нагадати."),
        ({"text": "подзвонити"}, "Скажи, коли нагадати."),
        ({"text": "подзвонити", "at": "2030-01-01T00:00:00+00:00"},
         "Так далеко я не нагадую."),
        ({"text": "подзвонити", "in_seconds": 0}, "Це вже минуло."),
        ({"text": "подзвонити", "in_seconds": -5}, "Це вже минуло."),
        ({"text": "подзвонити", "in_seconds": 30 * 24 * 3600 + 1},
         "Так далеко я не нагадую."),
    ],
)
async def test_a_bad_reminder_stores_nothing(tmp_path, arguments, spoken):
    notes = Intents(tmp_path / "intents.json")
    box = _toolbox(reminders=notes)

    assert await box._run_remind(arguments) == spoken
    assert notes.alive(now=10**12) == []


def test_delegate_names_the_hands_that_are_here():
    box = Toolbox(memory=None, state=State(),
                  delegate=lambda r, c=False, h="": Task(1, r, ""),
                  stop=lambda: 0, words=uk, has_executors=lambda: True,
                  hands=lambda: [("native-hands@desk", "native-hands", "desk",
                                  "панель на столі: світло, піни")])
    schema = box.verbs()["delegate"][0]
    described = schema["function"]["description"]
    assert "- desk: native-hands@desk — панель на столі: світло, піни" in described
    assert "hand" in schema["function"]["parameters"]["properties"]
    assert "hand" in described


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
    return Toolbox(memory=None, state=State(),
                   delegate=lambda r, c=False, h="": Task(1, r, ""),
                   stop=lambda: 0, words=uk, has_executors=lambda: False,
                   bodies=lambda: bodies)


def test_read_body_is_offered_only_when_something_reads():
    assert "read_body" in _with(_Bodies(_KITCHEN)).verbs()
    only_changes = {"p": {"name": "реле", "skills": [{"name": "on", "effect": "change"}]}}
    assert "read_body" not in _with(_Bodies(only_changes)).verbs()
    assert "read_body" not in _with(None).verbs()
    assert _with(None).read_only("read_body")


async def test_read_body_asks_the_part_and_says_its_answer():
    bodies = _Bodies(_KITCHEN)
    _schema, run = _with(bodies).verbs()["read_body"]
    assert await run({"part": "кухня", "skill": "temp"}) == "22.5 °C"
    assert bodies.called == [("kitchen@mac", "temp", {})]


async def test_read_body_never_changes_anything():
    bodies = _Bodies(_KITCHEN)
    _schema, run = _with(bodies).verbs()["read_body"]
    said = await run({"part": "кухня", "skill": "on"})
    assert "delegate" in said and bodies.called == []
    assert "No body" in await run({"part": "спальня", "skill": "temp"})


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

    # Voice toolset keeps mcp__* tools too.
    voice_verbs = box.verbs(toolset="voice")
    assert temp_name in voice_verbs and on_name in voice_verbs

    schema, run_temp = verbs[temp_name]
    assert "unit" in schema["function"]["parameters"]["properties"]
    assert await run_temp({"unit": "C"}) == "22.5 °C"
    assert bodies.called == [("kitchen@mac", "temp", {"unit": "C"})]


async def test_native_hands_run_direct_skill_blocks_banned_and_runs_safe(tmp_path):
    from heare import native_hands

    class _FakeHand:
        def __init__(self) -> None:
            self.ran: list[tuple[str, str]] = []

        async def _shell(self, command: str, cwd, limit: float, desk) -> str:
            self.ran.append((command, str(cwd)))
            return f"$ {command}\nexit 0\nok"

    hand = _FakeHand()
    ok_bad, msg_bad = await native_hands.run_direct_skill(hand, {"command": "sudo ls"})
    assert ok_bad is False
    assert "Not done:" in msg_bad
    assert hand.ran == []

    ok_good, msg_good = await native_hands.run_direct_skill(
        hand, {"command": "echo ok", "cwd": str(tmp_path)},
    )
    assert ok_good is True
    assert "exit 0" in msg_good
    assert hand.ran == [("echo ok", str(tmp_path))]
