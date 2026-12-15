"""The core, attached to stand-ins: what a person would notice.

No sound and no network. Every scenario is the core talking to the five
forms, so whatever passes here holds for any channel, model or executor
that has the form.
"""

from __future__ import annotations

import asyncio

import pytest

from heare.core import FAILURE_LINE, Core, Message, Permission, Task
from heare.core.i18n import _ as said_as
from heare.core.conversation import CONTEXTS_KEPT, HISTORY_TURNS
from heare.core.forms import grant_key, restricted
from heare.core.state import State
from heare.reactive.agent.language import uk
from heare.memory.book import Book
from heare.memory.journal import Journal
from tests.heare.fakes import Line, Page, Says, Script, open_room


async def test_a_message_is_answered_and_both_sides_are_kept():
    room = await open_room()
    room.model.will_say("Чотири.")
    room.says("Скільки буде два плюс два?")
    await room.settled()
    assert room.page.said == ["Чотири. "]
    assert [(r, t) for r, t, _ in room.memory.kept] == [
        ("user", "Скільки буде два плюс два?"), ("assistant", "Чотири."),
    ]
    await room.close()


async def test_the_answer_goes_where_the_question_came_from():
    room = await open_room()
    screen = Page("screen")
    room.core.add_output(screen)
    room.model.will_say("Тут.", "А тепер тут.")
    room.says("Де ти?", channel="screen")
    await room.settled()
    room.says("А тепер?")
    await room.settled()
    assert screen.said == ["Тут. "]
    assert room.page.said == ["А тепер тут. "]
    await room.close()


async def test_a_model_that_falls_over_still_ends_in_words():
    room = await open_room()
    room.model.will_say(Says("Зараз", fails=True), "Працюю.")
    room.says("Привіт")
    await room.settled()
    assert room.page.said[-1] == said_as(FAILURE_LINE)
    assert room.memory.kept[-1][:2] == ("assistant", said_as(FAILURE_LINE))
    room.says("А тепер?")
    await room.settled()
    assert room.page.said[-1] == "Працюю. "
    await room.close()


async def test_a_broken_output_is_an_event_not_a_crash():
    room = await open_room()
    room.page.broken = True
    events = room.core.state.subscribe()
    room.model.will_say("Привіт.")
    room.says("Привіт")
    await room.settled()
    kinds = []
    while not events.empty():
        kinds.append(events.get_nowait().kind)
    assert "failed" in kinds
    # The output refused before a word was asked for, so the model was
    # never paid for a reply nobody could receive; the next turn works.
    room.page.broken = False
    room.says("Ти тут?")
    await room.settled()
    assert room.page.said == ["Привіт. "]
    await room.close()


async def test_the_person_talking_ends_the_reply_and_is_answered():
    room = await open_room(slow=0.05)
    room.model.will_say("Це дуже довга відповідь про все на світі.", "Гаразд.")
    room.says("Розкажи щось")
    await room.until(lambda: room.page.speaking)
    room.says("Зачекай, інше питання")
    await room.settled()
    assert room.page.outcomes[0] == "stopped"
    assert room.page.said[-1] == "Гаразд. "
    assert len(room.model.asked) == 2
    await room.close()


async def test_a_nod_pauses_and_the_reply_carries_on():
    room = await open_room(slow=0.03)
    room.model.will_say("Перше друге третє четверте.")
    room.says("Розкажи")
    await room.until(lambda: room.page.speaking)
    room.starts()
    assert room.page.paused
    room.says("ага", ms=250)
    await room.settled()
    assert room.page.outcomes == ["done"]
    assert room.page.said == ["Перше друге третє четверте. "]
    assert len(room.model.asked) == 1
    await room.close()


async def test_a_cough_resumes_too():
    room = await open_room(slow=0.03)
    room.model.will_say("Перше друге третє.")
    room.says("Розкажи")
    await room.until(lambda: room.page.speaking)
    room.starts()
    room.line.port.nothing("text")
    await room.settled()
    assert room.page.outcomes == ["done"]
    await room.close()


async def test_stop_with_nothing_running_just_agrees():
    room = await open_room()
    room.says("стоп")
    await room.settled()
    assert room.page.said == ["Добре."]
    assert room.model.asked == []
    await room.close()


async def test_recall_is_said_as_found():
    room = await open_room()
    room.model.will_say(
        Says(calls=(("session_search", {"query": "відпустка"}),)),
        "Ти казав про це вчора.",
    )
    room.says("Що я казав про відпустку?")
    await room.settled()
    assert room.page.said == ["Ти казав про це вчора."]
    await room.close()


async def test_a_silent_lookup_does_not_claim_to_speak():
    room = await open_room()
    events = room.core.state.subscribe()
    room.model.will_say(
        Says(calls=(("session_search", {"query": "проект"}),)),
        Says(text="Гляну в профіль.", calls=(("session_search", {"query": "профіль"}),)),
        Says("Ти казав про це вчора."),
    )
    room.says("Що було з проектом?")
    await room.settled()

    speaking = []
    while not events.empty():
        event = events.get_nowait()
        if event.kind == "phase" and event.data.get("phase") == "speaking":
            speaking.append(event)
    assert len(speaking) == 1
    assert room.page.said == ["Ти казав про це вчора."]
    await room.close()


async def test_stop_while_speaking_skips_the_pending_lookup():
    room = await open_room(slow=0.08)
    room.model.will_say(Says(
        text="Зараз подивлюся, що там було.",
        calls=(("recall", {"query": "мама"}),),
    ))
    room.says("Що я казав про маму?")
    await room.until(lambda: room.page.speaking)
    room.page.stop()
    await room.settled()

    assert len(room.model.asked) == 1
    assert room.page.outcomes[-1] == "stopped"
    await room.close()


async def test_everything_that_happens_is_an_event():
    room = await open_room()
    events = room.core.state.subscribe()
    room.model.will_say("Привіт.")
    room.says("Привіт")
    await room.settled()
    seen = []
    while not events.empty():
        seen.append(events.get_nowait())
    kinds = [e.kind for e in seen]
    assert kinds.index("heard") < kinds.index("said")
    assert "phase" in kinds
    assert room.core.state.phase == "idle"
    assert room.core.state.snapshot()["parts"] == {
        "inputs": ["text"], "outputs": ["text"], "executors": [],
    }
    await room.close()


async def test_what_is_always_known_is_in_every_prompt():
    room = await open_room()
    room.memory.known = "Людину звати Назар."
    room.model.will_say("Привіт, Назаре.")
    room.says("Привіт")
    await room.settled()
    assert "Людину звати Назар." in room.model.asked[0][0]["content"]
    await room.close()


async def test_speech_not_meant_for_it_is_shown_and_not_answered():
    room = await open_room()
    events = room.core.state.subscribe()
    room.starts()
    room.line.port.overheard("text", "Чутно мене чи не чутно?")
    await room.settled()
    seen = [events.get_nowait() for _ in range(events.qsize())]
    assert [e.data["text"] for e in seen if e.kind == "overheard"] == ["Чутно мене чи не чутно?"]
    assert room.model.asked == [] and room.page.said == []
    await room.close()


async def test_room_talk_it_has_nothing_to_say_about_stays_silent_and_unkept():
    from heare.core import Message

    room = await open_room()
    room.model.will_say("SILENT")
    room.core.hear(Message(text="Так, я тобі передзвоню ввечері", channel="text",
                           addressed=False))
    await room.settled()
    assert room.page.said == [] and room.memory.kept == []
    assert room.core.history == []
    assert [e.data["why"] for e in room.core.state.journal if e.kind == "overheard"] == [
        "chose silence"
    ]
    assert "not to you by name" in room.model.asked[0][0]["content"]
    await room.close()


async def test_room_talk_worth_a_word_is_answered_like_any_turn():
    from heare.core import Message

    room = await open_room()
    room.model.will_say("Так, чую тебе добре.")
    room.core.hear(Message(text="Чутно мене чи ні?", channel="text", addressed=False))
    await room.settled()
    assert room.page.said == ["Так, чую тебе добре. "]
    assert len(room.model.asked) == 1  # decided and answered in one go
    assert [r for r, _, _ in room.memory.kept] == ["user", "assistant"]
    await room.close()


async def test_room_talk_does_not_end_a_reply_in_progress():
    from heare.core import Message

    room = await open_room(slow=0.04)
    room.model.will_say("Раз два три чотири п'ять.")
    room.says("Порахуй")
    await room.until(lambda: room.page.speaking)
    room.core.hear(Message(text="Ну таке", channel="text", addressed=False))
    await room.settled()
    assert room.page.outcomes == ["done"]
    assert len(room.model.asked) == 1
    await room.close()


async def test_a_turn_records_how_long_it_took():
    room = await open_room()
    events = room.core.state.subscribe()
    room.model.will_say("Чотири.")
    room.says("Скільки буде два плюс два?")
    await room.settled()

    said = []
    while not events.empty():
        event = events.get_nowait()
        if event.kind == "said":
            said.append(event.data)
    assert len(said) == 1
    data = said[0]
    assert 0 <= data["first"] <= data["seconds"]
    assert data["calls"] == 1
    assert data["looked"] == 0
    await room.close()


async def test_a_short_answer_that_starts_like_the_word_for_silence_is_still_said():
    from heare.core import Message

    room = await open_room()
    room.model.will_say("Мо")
    room.core.hear(Message(text="Як буде «може» скорочено?", channel="text", addressed=False))
    await room.settled()
    assert room.page.said == ["Мо "]
    await room.close()


async def test_hydrate_puts_the_journals_last_turns_before_the_new_question():
    room = await open_room()
    room.core.hydrate([
        {"role": "user", "content": "старе питання"},
        {"role": "assistant", "content": "стара відповідь"},
    ])
    room.model.will_say("нова відповідь")
    room.says("нове")
    await room.settled()

    asked = room.model.asked[0]
    old_question = {"role": "user", "content": "старе питання"}
    old_answer = {"role": "assistant", "content": "стара відповідь"}
    new_question = {"role": "user", "content": "нове"}
    assert (
        asked.index(old_question)
        < asked.index(old_answer)
        < asked.index(new_question)
    )
    await room.close()


async def test_hydrate_ignores_malformed_entries_and_keeps_the_last_turns():
    room = await open_room()
    entries = [
        {"role": "system", "content": "не розмова"},
        {"role": "user", "content": ""},
        {"role": "user"},
        {"role": "tool", "content": "результат"},
        "not a dict",
        None,
    ]
    entries += [
        {"role": "user" if index % 2 == 0 else "assistant",
         "content": f"репліка {index}"}
        for index in range(HISTORY_TURNS + 4)
    ]
    room.core.hydrate(entries)

    assert len(room.core.history) == HISTORY_TURNS
    assert room.core.history[-1] == {
        "role": "user" if (HISTORY_TURNS + 3) % 2 == 0 else "assistant",
        "content": f"репліка {HISTORY_TURNS + 3}",
    }
    assert all(m["role"] in {"user", "assistant"} for m in room.core.history)
    await room.close()


async def test_an_executor_can_ask_the_person_and_gets_their_words():
    from heare.core import Message, Task

    room = await open_room()
    task = Task(id=1, request="перевір", executor="opencode")
    asking = asyncio.create_task(room.core._question_of(task, "який файл?"))

    for _ in range(50):
        if room.core.state.question is not None:
            break
        await asyncio.sleep(0.01)
    question = room.core.state.question
    assert question is not None and question.text == "який файл?"
    assert any(e.kind == "question" for e in room.core.state.journal)

    room.core.hear(Message(text="той, що в /tmp", channel="text"))
    answer = await asyncio.wait_for(asking, 2.0)
    assert answer == "той, що в /tmp"
    assert room.core.state.question is None
    assert any(e.kind == "question_closed" for e in room.core.state.journal)
    assert ("user", "той, що в /tmp", "text") in room.memory.kept
    assert {"role": "user", "content": "той, що в /tmp"} in room.core.history
    await room.close()


async def test_the_journal_does_not_duplicate_a_turn_the_book_wrote(tmp_path):
    journal = Journal(tmp_path / "events")
    book = Book(
        tmp_path / "heare.db", profile_dir=tmp_path / "memory", journal=journal
    )
    model, line, page = Script(), Line(), Page()
    core = Core(model, memory=book, names=frozenset({"дока"}), words=uk)
    core.add_input(line)
    core.add_output(page)
    model.will_say("вітаю")

    running = [
        asyncio.create_task(core.run()),
        asyncio.create_task(journal.run(core.state)),
    ]
    try:
        await asyncio.sleep(0)
        core.hear(Message(text="привіт", channel="text"))
        for _ in range(200):
            if len(journal.tail_messages()) == 2:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        assert len(journal.tail_messages()) == 2
    finally:
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        book.close()


class Gate:
    """Lets through what it is told to; remembers what it was shown."""

    def __init__(self, *verdicts, fails: bool = False) -> None:
        self.verdicts = list(verdicts)
        self.fails = fails
        self.shown: list[tuple[str, str, str]] = []

    async def decide(self, task, talk, what, detail):
        self.shown.append((task.request, what, detail))
        if self.fails:
            raise RuntimeError("no model")
        return self.verdicts.pop(0)


async def test_the_phase_follows_the_sound_to_its_end():
    """The text ends long before the room stops hearing it; when the body
    says the sound ended, the phase is idle at once — not at the next event
    (25 October: «speaking» for a minute and more after she fell silent)."""

    class Speaker(Page):
        sounding = False

        @property
        def speaking(self) -> bool:
            return self._busy or self.sounding

    room = await open_room()
    speaker = Speaker("voice")
    room.core.add_output(speaker)
    room.model.will_say("Привіт.")
    speaker.sounding = True
    room.says("Привіт", channel="voice")
    await room.until(lambda: speaker.said and room.core._turn is None)
    assert room.core.state.phase == "speaking"

    speaker.sounding = False
    room.core.port.sounded()
    assert room.core.state.phase == "idle"
    await room.close()


async def test_a_broken_take_does_not_stop_the_conversation():
    class BrokenContext(Page):
        broken_once = True

        def context(self):
            if self.broken_once:
                self.broken_once = False
                raise RuntimeError("no context")
            return ""

    room = await open_room()
    room.core.add_output(BrokenContext("broken"))
    events = room.core.state.subscribe()
    room.says("Привіт")
    await room.settled()

    assert room.page.said[-1] == said_as(FAILURE_LINE)
    assert ("assistant", said_as(FAILURE_LINE), "text") in room.memory.kept
    kinds = []
    while not events.empty():
        kinds.append(events.get_nowait().kind)
    assert "failed" in kinds

    room.model.will_say("Працюю.")
    room.says("Ти тут?")
    await room.settled()
    assert room.page.said[-1] == "Працюю. "
    await room.close()


async def test_the_contexts_of_past_turns_are_kept_and_bounded():
    room = await open_room()
    for i in range(CONTEXTS_KEPT + 2):
        room.model.will_say(Says("Так."))
        room.says(f"слово {i}")
        await room.until(lambda n=i: len(room.model.asked) > n and room.core.state.phase == "idle")
    assert len(room.core.contexts) == CONTEXTS_KEPT
    assert room.core.contexts[-1] is room.core.last_context
    assert "verbs" in room.core.contexts[-1]
    await room.close()


async def test_stop_is_heard_without_asking_the_model():
    room = await open_room()
    room.model.will_say(Says(calls=(("stop_work", {}),)))
    room.says("Зупини все, що робиш, будь ласка")
    await room.settled()
    assert len(room.model.asked) == 1 and room.page.said
    await room.close()


async def test_stop_all_asks_the_part_that_owns_each_running_task():
    from heare.core.forms import Task

    room = await open_room()
    task = Task(id=3, request="fix", executor="hands@host", status="running")
    room.core.state.tasks[3] = task
    called: list[int] = []

    class Tools:
        async def cancel(self, found):
            called.append(found.id)
            return True

    room.core._tools = Tools()

    assert await room.core.stop_all() == 1
    assert called == [3]
    assert task.status == "stopped"
    await room.close()


async def test_a_task_carries_its_run_and_plan_into_the_view_and_the_known_record():
    room = await open_room()
    plan = "\n".join(f"step {i}" for i in range(8))
    task_id = room.core.report_skill_task(
        "omp@mac", None, "fix the tests", "running",
        step="editing", run="run-7", plan=plan)
    task = room.core.state.tasks[task_id]

    assert (task.run_id, task.plan) == ("run-7", plan)
    assert task.view()["run_id"] == "run-7" and task.view()["plan"] == plan
    known = room.core._known()
    assert "run-7" in known
    for step in (0, 5):
        assert f"step {step}" in known
    assert "step 6" not in known

    room.core.report_skill_task("omp@mac", task_id, "fix the tests", "stopped",
                                result="done")
    assert task.status == "stopped"
    assert (task.run_id, task.plan) == ("run-7", plan)
    await room.close()


async def test_core_steers_and_interrupts_through_the_part_that_owns_the_task():
    from heare.core.forms import Task

    room = await open_room()
    task = Task(id=11, request="fix", executor="hands@host", status="running")
    room.core.state.tasks[11] = task
    called: list[tuple] = []

    class Tools:
        async def steer(self, found, text):
            called.append(("steer", found.id, text))
            return True

        async def interrupt(self, found):
            called.append(("interrupt", found.id))
            return True

    room.core._tools = Tools()

    assert await room.core.steer_task(11, "focus on the failing test") is True
    assert task.status == "running"
    assert await room.core.interrupt_task(11) is True
    assert called == [("steer", 11, "focus on the failing test"),
                      ("interrupt", 11)]
    assert task.status == "stopped"
    assert await room.core.steer_task(99, "nobody") is False
    assert await room.core.interrupt_task(99) is False
    await room.close()


def test_two_channels_keep_their_own_facts_and_the_newest_wins():
    state = State()
    assert state.note("eyes", "playing", ["Music"]) is True
    assert state.note("phone", "playing", ["Podcast"]) is True

    assert state.around[("eyes", "playing")] == ["Music"]
    assert state.around[("phone", "playing")] == ["Podcast"]
    assert state.around_any("playing") == ["Podcast"]
    assert state.snapshot()["around"] == {"playing": ["Podcast"]}


def test_a_note_without_a_channel_does_not_overwrite_a_real_one():
    state = State()
    state.note("eyes", "playing", ["Music"])
    state.note("", "playing", ["An old part"])

    assert state.around[("eyes", "playing")] == ["Music"]
    assert state.around[("", "playing")] == ["An old part"]


async def test_playing_from_a_channel_holds_the_room_talk():
    room = await open_room()
    room.line.port.note("eyes", "playing", ["Music"])
    room.core.hear(Message(text="Я знову закохався", channel="text",
                           addressed=False))
    await room.settled()
    assert room.page.said == []
    assert [e.data["why"] for e in room.core.state.journal
            if e.kind == "overheard"] == ["playing"]
    await room.close()


def test_a_permission_view_carries_its_detail_and_tier():
    asked = Permission(1, 2, "omp@mac", "write a file", "it changes a file",
                       detail="a.txt", tier="write")

    assert asked.view()["detail"] == "a.txt"
    assert asked.view()["tier"] == "write"


async def _answer(room, allowed=True, scope="once"):
    await room.until(lambda: room.core.state.permission is not None)
    asked = room.core.state.permission
    assert room.core.permit(asked.id, allowed, scope)
    return asked


async def test_a_once_yes_is_not_kept_for_the_next_call():
    room = await open_room()
    task = Task(id=1, request="write", executor="omp")
    first = asyncio.create_task(
        room.core._ask(task, "write a", "change", "a.txt", scope="once"))
    await _answer(room)

    assert (await first)[0] is True
    assert task.approved == set()
    assert room.core.state.grants == set()

    second = asyncio.create_task(room.core._ask(task, "write a", "change", "a.txt"))
    await _answer(room, allowed=False)
    assert (await second)[0] is False
    await room.close()


async def test_a_task_yes_holds_for_that_exact_action_only():
    room = await open_room()
    task = Task(id=1, request="write", executor="omp")
    first = asyncio.create_task(
        room.core._ask(task, "write a", "change", "a.txt", scope="task"))
    await _answer(room, scope="task")
    assert (await first)[0] is True
    assert task.approved == {("write a", "a.txt")}

    # The same action in the same task is no longer a question.
    assert (await room.core._ask(task, "write a", "change", "a.txt"))[0] is True

    # Another path is.
    other = asyncio.create_task(room.core._ask(task, "write a", "change", "b.txt"))
    await _answer(room, allowed=False)
    assert (await other)[0] is False
    await room.close()


async def test_a_session_yes_holds_across_tasks_for_one_executor():
    room = await open_room()
    task = Task(id=1, request="write", executor="omp")
    first = asyncio.create_task(
        room.core._ask(task, "write a", "change", "a.txt", scope="session"))
    await _answer(room, scope="session")
    assert (await first)[0] is True
    assert room.core.state.grants == {grant_key("omp", "write", "write a", "a.txt")}

    # A new task, same executor and tier: already allowed.
    other_task = Task(id=2, request="again", executor="omp")
    assert (await room.core._ask(other_task, "write a", "change", "a.txt"))[0] is True

    # Another executor is not covered.
    stranger = asyncio.create_task(
        room.core._ask(Task(id=3, request="x", executor="other"),
                       "write a", "change", "a.txt"))
    await _answer(room, allowed=False)
    assert (await stranger)[0] is False
    await room.close()


def test_a_write_grant_covers_a_read_never_the_reverse_and_exec_is_its_own():
    room = Core(None, words=uk)
    room.state.grants.add(grant_key("omp", "write", "edit", "edit"))

    assert room._granted("omp", "read", "edit", "edit") is True
    assert room._granted("omp", "write", "edit", "edit") is True
    assert room._granted("omp", "exec", "edit", "edit") is False
    assert room._granted("omp", "write", "edit", "other") is False

    room.state.grants.add(grant_key("omp", "read", "inspect", "inspect"))
    assert room._granted("omp", "read", "inspect", "inspect") is True
    assert room._granted("omp", "write", "inspect", "inspect") is False

    room.state.grants.add(grant_key("omp", "exec", "run", "run"))
    assert room._granted("omp", "exec", "run", "run") is True
    assert room._granted("omp", "write", "run", "run") is False
    assert room._granted("omp", "read", "run", "run") is False


@pytest.mark.parametrize("detail", [
    "cat ~/.ssh/id_rsa",
    "cat ~/.ssh/id_ed25519",
    "write .env",
    "edit .env.local",
    "cat /home/me/id_rsa",
    "aws ~/.aws/credentials",
    "gpg ~/.gnupg/private-keys-v1.d",
    "cat ~/.heare/machine/token",
    "cat ~/.heare/memory/journal/events.jsonl",
    "cat ~/.netrc",
    "security find-generic-password login.keychain",
])
def test_secret_paths_are_restricted(detail):
    assert restricted(detail) is True


@pytest.mark.parametrize("detail", [
    "write a.txt",
    "edit src/environment.py",
    "grep ssh_key_usage docs/",
])
def test_ordinary_paths_are_not_restricted(detail):
    assert restricted(detail) is False


def test_new_secret_paths_and_shapes_are_caught():
    from heare.core.forms import _SECRET_TEXT

    for detail in ("cat ~/.npmrc", "cat ~/.pypirc", "cat ~/.git-credentials",
                   "cat ~/.ssh/id_ecdsa", "cat ~/.ssh/id_dsa",
                   "cat ~/.kube/config", "cat kubeconfig"):
        assert restricted(detail), detail

    assert _SECRET_TEXT.search("GROQ_API_KEY=gsk_abcdefghijklmnopqrstuvwxyz0123456789")
    assert _SECRET_TEXT.search("token gsk_abcdefghijklmnopqrstuvwxyz0123456789")
    assert _SECRET_TEXT.search("TELEGRAM_BOT_TOKEN=123456789:AAbCdEfGhIjKlMnOpQrStUvWxYz")
    assert not _SECRET_TEXT.search("ordinary text here")


async def test_a_restricted_path_is_asked_even_with_a_grant_and_never_kept():
    room = await open_room()
    task = Task(id=1, request="read the key", executor="omp")
    # A grant that would cover the action if the path were ordinary.
    room.core.state.grants.add(grant_key("omp", "write", "read key", "cat ~/.ssh/id_rsa"))

    pending = asyncio.create_task(room.core._ask(
        task, "read key", "change", "cat ~/.ssh/id_rsa", scope="session"))
    await room.until(lambda: room.core.state.permission is not None)
    assert room.core.state.permission.detail == "cat ~/.ssh/id_rsa"
    assert room.core.state.permission.tier == "write"
    assert room.core.permit(room.core.state.permission.id, True, "session")
    assert (await pending)[0] is True

    # Nothing new was kept, in either the task or the session.
    assert task.approved == set()
    assert room.core.state.grants == {grant_key("omp", "write", "read key", "cat ~/.ssh/id_rsa")}

    # It asks again rather than reusing the earlier yes.
    again = asyncio.create_task(room.core._ask(
        task, "read key", "change", "cat ~/.ssh/id_rsa", scope="session"))
    await _answer(room, allowed=False)
    assert (await again)[0] is False
    await room.close()


async def test_a_child_no_does_not_hold_another_child():
    room = await open_room()
    first = asyncio.create_task(room.core.ask_child("write_file", "/tmp/a"))
    await room.until(lambda: room.core.state.permission is not None)
    asked = room.core.state.permission
    second = asyncio.create_task(room.core.ask_child("write_file", "/tmp/b"))
    assert room.core.permit(asked.id, False)
    assert (await first)[0] is False

    await room.until(lambda: room.core.state.permission is not None
                     and room.core.state.permission.id != asked.id)
    assert room.core.permit(room.core.state.permission.id, True)
    assert (await second)[0] is True
    await room.close()


async def test_a_child_question_that_nobody_answers_frees_the_gate():
    room = await open_room()
    room.core.permission_reminder = 0.01
    try:
        allowed, why = await room.core.ask_child(
            "write_file", "/tmp/a", wait_s=0.02)
        assert allowed is False and why
        assert room.core.state.permission is None

        again = asyncio.create_task(
            room.core.ask_child("write_file", "/tmp/b", wait_s=1.0))
        await room.until(lambda: room.core.state.permission is not None)
        assert room.core.permit(room.core.state.permission.id, True)
        assert (await again)[0] is True
    finally:
        await room.close()


async def test_a_task_yes_belongs_to_its_turn_not_the_process():
    room = await open_room()
    try:
        first = asyncio.create_task(
            room.core.ask_action("run", "echo hi", "exec"))
        await room.until(lambda: room.core.state.permission is not None)
        assert room.core.permit(room.core.state.permission.id, True, "task")
        assert (await first)[0] is True

        room.core._turn_serial += 1
        second = asyncio.create_task(
            room.core.ask_action("run", "echo hi", "exec"))
        await room.until(lambda: room.core.state.permission is not None)
        assert room.core.permit(room.core.state.permission.id, False)
        assert (await second)[0] is False
    finally:
        await room.close()


async def test_the_model_owns_the_history_and_a_bare_core_gets_a_buffer():
    from heare.reactive.agent.chat import Chat

    class _Settings:
        context_tokens = 6000

    chat = Chat(_Settings())
    room = Core(chat, words=uk)
    chat.seed_history([{"role": "user", "content": "one"}])
    assert room.history == [{"role": "user", "content": "one"}]
    room.history.append({"role": "assistant", "content": "two"})
    assert chat.history[-1]["content"] == "two"
    room.hydrate([{"role": "user", "content": "three"}])
    assert chat.history == [{"role": "user", "content": "three"}]

    bare = Core(None, words=uk)
    bare.history.append({"role": "user", "content": "x"})
    bare.hydrate([{"role": "assistant", "content": "y"}])
    assert bare.history == [{"role": "assistant", "content": "y"}]


async def test_stop_all_also_calls_child_runs():
    room = await open_room()
    called: list[int] = []

    async def stop_runs() -> int:
        called.append(1)
        return 3

    room.core.stop_runs = stop_runs
    assert await room.core.stop_all() == 3
    assert called == [1]
    await room.close()


async def test_a_restricted_read_is_not_free():
    room = await open_room()
    task = Task(id=1, request="read the key", executor="omp")
    pending = asyncio.create_task(
        room.core._ask(task, "read key", "read", "cat ~/.ssh/id_rsa"))

    await _answer(room, allowed=False)
    assert (await pending)[0] is False
    await room.close()


async def test_a_restricted_verb_result_is_redacted_before_the_journal():
    class Secrets:
        async def read(self, args):
            return "SECRET"

        def verbs(self):
            return {"read secret": (
                {"type": "function", "function": {"name": "read secret"}}, self.read)}

        def acknowledging(self):
            return set()

    room = Core(None, words=uk)
    room.attach_tools(Secrets())
    reader = room.state.subscribe()
    result = await room._run_verb(
        {"name": "read secret", "arguments": {"path": "~/.ssh/id_rsa"}})
    assert result == "SECRET"
    events = [reader.get_nowait() for _ in range(reader.qsize())]
    seen = next(event for event in events if event.kind == "verb_result")
    assert "SECRET" not in seen.data["result"]
    assert seen.data["result"]


async def test_a_secret_in_the_result_is_redacted_even_when_the_call_is_ordinary():
    class Env:
        async def read(self, args):
            return "AWS_ACCESS_KEY_ID=AKIAABCDEFGHIJKLMNOP\nordinary tail"

        def verbs(self):
            return {"read env": (
                {"type": "function", "function": {"name": "read env"}}, self.read)}

        def acknowledging(self):
            return set()

    room = Core(None, words=uk)
    room.attach_tools(Env())
    reader = room.state.subscribe()
    result = await room._run_verb(
        {"name": "read env", "arguments": {"command": "printenv"}})
    assert "AKIA" in result  # the model still sees the real answer
    events = [reader.get_nowait() for _ in range(reader.qsize())]
    seen = next(event for event in events if event.kind == "verb_result")
    assert "AKIA" not in seen.data["result"]
    assert seen.data["result"]


async def test_a_normal_verb_result_reaches_the_journal_unchanged():
    class Normal:
        async def read(self, args):
            return "ordinary text"

        def verbs(self):
            return {"read file": (
                {"type": "function", "function": {"name": "read file"}}, self.read)}

        def acknowledging(self):
            return set()

    room = Core(None, words=uk)
    room.attach_tools(Normal())
    reader = room.state.subscribe()
    await room._run_verb({"name": "read file", "arguments": {"path": "a.txt"}})
    events = [reader.get_nowait() for _ in range(reader.qsize())]
    seen = next(event for event in events if event.kind == "verb_result")
    assert seen.data["result"] == "ordinary text"


async def test_a_session_yes_is_for_the_exact_detail_only():
    room = await open_room()
    task = Task(id=1, request="write", executor="omp")
    first = asyncio.create_task(
        room.core._ask(task, "write a", "change", "a.txt", scope="session"))
    await _answer(room, scope="session")
    assert (await first)[0] is True
    assert room.core.state.grants == {grant_key("omp", "write", "write a", "a.txt")}

    other = asyncio.create_task(
        room.core._ask(task, "write a", "change", "b.txt"))
    await _answer(room, allowed=False)
    assert (await other)[0] is False
    await room.close()


async def test_voice_passes_channel_and_is_urgent_voice_to_model():
    seen: list[tuple[str, bool]] = []

    class ChannelAwareModel:
        async def reply(self, messages, verbs, *, channel="", is_urgent_voice=False):
            seen.append((channel, is_urgent_voice))
            yield {"type": "delta", "text": "Гаразд."}

    room = await open_room()
    room.core.model = ChannelAwareModel()
    room.core.add_output(Page("voice"))
    try:
        room.says("Привіт", channel="voice")
        await room.settled()
        room.says("Привіт", channel="text")
        await room.settled()
        assert seen == [("voice", True), ("text", False)]
    finally:
        await room.close()


async def test_foreground_turn_ask_action_speaks_prompt_and_resumes_on_yes():
    class ActionModel:
        def __init__(self, core: Core) -> None:
            self.core = core
            self.allowed: list[bool] = []

        async def reply(self, messages, verbs, *, channel="", is_urgent_voice=False):
            ok, _why = await self.core.ask_action("run", "echo hi", "exec")
            self.allowed.append(ok)
            yield {"type": "delta", "text": "Виконано." if ok else "Скасовано."}

    room = await open_room()
    model = ActionModel(room.core)
    room.core.model = model
    room.core.add_output(Page("voice"))
    try:
        room.says("Запусти", channel="voice")
        await room.until(lambda: room.core.state.permission is not None
                         and len(room.core.outputs["voice"].said) >= 1)
        prompt_said = room.core.outputs["voice"].said[-1]
        assert "run" in prompt_said
        turn = room.core._turn
        assert turn is not None and not turn.done()

        room.says("так", channel="voice")
        await room.settled()
        assert not turn.cancelled()
        assert model.allowed == [True]
        assert room.core.outputs["voice"].said[-1] == "Виконано."
        assert room.core.state.permission is None

        # Denial ("ні") also resumes the foreground turn cleanly without cancelling it.
        room.says("Ще раз", channel="voice")
        await room.until(lambda: room.core.state.permission is not None)
        room.says("ні", channel="voice")
        await room.settled()
        assert model.allowed == [True, False]
        assert room.core.outputs["voice"].said[-1] == "Скасовано."
    finally:
        await room.close()


async def test_denying_foreground_permission_does_not_emit_duplicate_approval():
    class _GateInterruptModel:
        def __init__(self, core) -> None:
            self.core = core
            self.allowed: list[bool] = []

        async def reply(self, messages, verbs, **_):
            allowed, _why = await self.core.ask_action("write_file", "notes.txt", "write")
            self.allowed.append(allowed)
            if not allowed:
                yield {
                    "type": "interrupt",
                    "thread_id": "t-gate",
                    "payload": {
                        "kind": "approval",
                        "tool": "write_file",
                        "arguments": {"path": "notes.txt"},
                        "reason": "",
                    },
                }
                return
            yield {"type": "delta", "text": "Done."}

    room = await open_room()
    model = _GateInterruptModel(room.core)
    room.core.model = model
    room.core.add_output(Page("voice"))
    try:
        room.says("Write notes", channel="voice")
        await room.until(lambda: room.core.state.permission is not None)
        perm_id = room.core.state.permission.id
        assert room.core.permit(perm_id, False)
        await room.settled()

        assert model.allowed == [False]
        assert room.core.state.approval is None
        assert not [e for e in room.core.state.journal if e.kind == "approval"]
        assert room.core.outputs["voice"].said[-1] == "Добре, не буду."
    finally:
        await room.close()


async def test_stop_during_permission_halts_and_closes_permission():
    from heare.reactive.agent.language import uk

    stopped_runs = 0

    async def _stop_runs() -> int:
        nonlocal stopped_runs
        stopped_runs += 1
        return 1

    room = await open_room()
    room.core._words = uk
    room.core.add_output(Page("voice"))
    room.core.stop_runs = _stop_runs
    try:
        ask = asyncio.create_task(room.core.ask_child("run", "rm -rf /tmp/x", "exec"))
        await room.until(lambda: room.core.state.permission is not None)

        room.says("стоп", channel="voice")
        await room.settled()
        allowed, _why = await ask

        assert allowed is False
        assert stopped_runs == 1
        assert room.core.state.permission is None
        assert room.core.outputs["voice"].said[-1] == "Зупинив."
    finally:
        await room.close()


async def test_reentrant_say_keeps_speaking_state_until_outer_finishes():
    class _NestedAskModel:
        def __init__(self, core) -> None:
            self.core = core
            self.inner_finished = False
            self.speaking_after_inner = False

        async def reply(self, messages, verbs, **_):
            yield {"type": "delta", "text": "Checking first. "}
            allowed, _why = await self.core.ask_action("write_file", "a.txt", "write")
            self.inner_finished = True
            out = self.core.outputs["voice"]
            self.speaking_after_inner = self.core._is_output_speaking(out)
            yield {"type": "delta", "text": "Done." if allowed else "Skipped."}

    room = await open_room()
    model = _NestedAskModel(room.core)
    room.core.model = model
    room.core.add_output(Page("voice"))
    try:
        room.says("Go", channel="voice")
        await room.until(lambda: room.core.state.permission is not None)
        assert room.core.permit(room.core.state.permission.id, True)
        await room.settled()

        assert model.inner_finished is True
        assert model.speaking_after_inner is True
        assert room.core.settled is True
        assert room.core._speaking_depth == {}
    finally:
        await room.close()


async def test_non_person_message_honors_registered_output_channel():
    room = await open_room()
    voice = Page("voice")
    room.core.add_output(voice)
    try:
        # Last person channel is "page"
        room.says("Hello", channel="page")
        await room.settled()
        assert room.core._last_channel == "page"

        # Non-person message targeting registered "voice" channel routes to voice
        room.core.hear(Message(text="Voice alert", channel="voice", person=False, verbatim=True))
        await room.settled()
        assert voice.said[-1] == "Voice alert"

        # Non-person message targeting unregistered "loops" falls back to _last_channel ("page")
        room.core.hear(Message(text="Chat note", channel="loops", person=False, verbatim=True))
        await room.settled()
        assert room.page.said[-1] == "Chat note"
    finally:
        await room.close()
