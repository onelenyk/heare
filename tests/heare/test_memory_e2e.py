"""Memory, end to end: real stores, a restart, and what the model sees.

These tests build the app's memory stack over a temporary root — a real
``Book`` over SQLite, a real ``Journal`` over JSONL, a real ``Profile``
over Markdown, and the core in front of them — then restart it over the
same files. ``Book``, ``Journal`` and ``Core`` are the production ones;
only the model and the parts are stand-ins.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from heare.core import Core, Message
from heare.reactive.agent.language import uk
from heare.memory import search
from heare.memory.book import Book
from heare.memory.contracts import CONFIRMED, Fact
from heare.memory.facts import SQLiteFacts
from heare.memory.journal import Journal
from heare.memory.profile import Profile
from heare.reactive.tools import Toolbox

from tests.heare.fakes import Line, Page, Script


async def build_rig(root: Path, model: Script) -> Rig:
    """A live stack over ``root``: the same files a restart reopens."""
    journal = Journal(root / "events")
    book = Book(root / "heare.db", profile_dir=root / "memory", journal=journal)

    async def prompt() -> str:
        return "Ти heare."

    core = Core(
        model, memory=book, names=frozenset({"дока"}), words=uk, prompt=prompt
    )
    line, page = Line(), Page()
    core.add_input(line)
    core.add_output(page)
    toolbox = Toolbox()
    core.attach_tools(toolbox)
    from tests.heare.plugin_support import boot_plugin_features

    plugin_host, plugin_kernel = await boot_plugin_features(
        toolbox, root, ("session_search",), {"memory": book}
    )
    core.hydrate(journal.tail_messages())
    task = asyncio.create_task(core.run())
    await asyncio.sleep(0)
    return Rig(root, model, journal, book, core, line, page, task,
               plugin_host=plugin_host, plugin_kernel=plugin_kernel)


@dataclass
class Rig:
    root: Path
    model: Script
    journal: Journal
    book: Book
    core: Core
    line: Line
    page: Page
    _task: asyncio.Task
    plugin_host: object | None = None
    plugin_kernel: object | None = None

    async def say(self, text: str, timeout: float = 3.0) -> None:
        """Speak a turn and wait until it has actually been answered."""
        self.core.hear(Message(text=text, channel="text"))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            await asyncio.sleep(0.02)
            if self.core.settled:
                return
        raise AssertionError("the core never settled")

    async def close(self) -> None:
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        if self.plugin_host is not None:
            self.plugin_host.close()
        if self.plugin_kernel is not None:
            await self.plugin_kernel.stop()
        self.book.close()

    async def restart(self, model: Script) -> Rig:
        """Close this rig, then open another over the same files."""
        await self.close()
        return await build_rig(self.root, model)


async def test_a_profile_fact_is_in_the_prompt_after_a_restart(tmp_path):
    Profile(tmp_path / "memory").write("user", "Мене звати Назар.")

    rig = await build_rig(tmp_path, Script())
    try:
        rig.model.will_say("Привіт.")
        await rig.say("Привіт")

        rig = await rig.restart(Script())
        rig.model.will_say("Тебе звати Назар.")
        await rig.say("Як мене звати?")

        asked = rig.model.asked[0]
        assert "Назар" in asked[0]["content"]
        turns = [(m["role"], m["content"].strip()) for m in asked[1:]]
        assert ("user", "Привіт") in turns
        assert ("assistant", "Привіт.") in turns
        assert turns.index(("user", "Привіт")) < turns.index(
            ("user", "Як мене звати?")
        )
    finally:
        await rig.close()


async def test_session_search_finds_what_was_said_before_the_restart(
    tmp_path, monkeypatch
):
    from tests.heare.fakes import Says

    # A turn made seconds ago is not yet "a memory" to the real search:
    # the app waits 90 seconds so a question cannot answer itself. The
    # restart here is instant, so collapse that window and keep the rest
    # of the recall path real — FTS over SQLite, the same tool lookup,
    # and the same spoken answer.
    from heare.reactive.agent.chat import Chat

    monkeypatch.setattr(search, "NOT_YET_A_MEMORY_S", 0.0)

    class _FakeSettings:
        llm_provider = "deepseek"
        deepseek_api_key = "test-key"
        deepseek_model = "deepseek-chat"
        deepseek_base_url = "https://api.deepseek.com/v1"

    rig = await build_rig(tmp_path, Script())
    try:
        rig.model.will_say("Запам'ятав.")
        await rig.say("Мій колір — синій.")

        script2 = Script()
        chat2 = Chat(_FakeSettings())

        async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
            async for ev in script2.reply(messages, tools or []):
                yield ev

        monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
        rig = await rig.restart(chat2)
        chat2.attach_tools(rig.core._tools)
        script2.will_say(
            Says(calls=(("session_search", {"query": "колір"}),)),
            "Ти казав, що синій.",
        )
        await rig.say("Що я казав про колір?")

        tool_messages = [
            m["content"] for m in script2.asked[1] if m.get("role") == "tool"
        ]
        assert any("синій" in m for m in tool_messages)
        assert "Ти казав, що синій." in rig.page.said[-1]
    finally:
        await rig.close()


async def test_forgetting_removes_the_turn_and_clearing_the_profile_removes_the_fact(
    tmp_path,
):
    memory = tmp_path / "memory"
    Profile(memory).write("user", "Мене звати Назар.")

    rig = await build_rig(tmp_path, Script())
    try:
        rig.model.will_say("Добре.")
        await rig.say("Запам'ятай це.")
        ids = [
            event["id"] for event in rig.journal.events()
            if event.get("kind") in ("heard", "said")
        ]
        rig.journal.forget(ids)
        assert rig.journal.tail_messages() == []

        Profile(memory).write("user", "")
        rig = await rig.restart(Script())
        rig.model.will_say("Не знаю.")
        await rig.say("Привіт")

        assert all(
            m["content"].strip() != "Запам'ятай це." for m in rig.core.history
        )
        system = rig.model.asked[0][0]["content"]
        assert "Назар" not in system
        assert "Запам'ятай це" not in system
    finally:
        await rig.close()


async def test_the_book_and_the_shared_store_see_the_same_facts(tmp_path):
    shared = SQLiteFacts(tmp_path / "heare.db")
    fact_id = shared.add(Fact(
        subject="owner", predicate="name", value="Назар",
        text="Тебе звати Назар.", source="consolidated",
        trust="user_confirmed", status=CONFIRMED,
    ))
    assert fact_id is not None

    book = Book(
        tmp_path / "heare.db", profile_dir=tmp_path / "memory", facts=shared
    )
    try:
        assert "Тебе звати Назар." in await book.always()
    finally:
        book.close()


async def test_the_journal_and_the_book_see_the_same_turn(tmp_path):
    rig = await build_rig(tmp_path, Script())
    try:
        rig.model.will_say("Вітаю.")
        await rig.say("Привіт")

        tail = rig.journal.tail_messages()
        assert [(m["role"], m["content"].strip()) for m in tail] == [
            ("user", "Привіт"),
            ("assistant", "Вітаю."),
        ]

        exchanges = await rig.book.recent(5)
        assert len(exchanges) == 1
        assert exchanges[0]["user"].strip() == "Привіт"
        assert exchanges[0]["agent"].strip() == "Вітаю."
    finally:
        await rig.close()


async def test_search_sessions_when_filters_without_attribute_error(tmp_path):
    from datetime import datetime, timedelta

    book = Book(tmp_path / "heare.db", profile_dir=tmp_path / "memory")
    try:
        now = datetime.now()
        old_ts = (now - timedelta(days=3)).timestamp()
        today_ts = now.timestamp()

        book._store.log_user_turn("Старе обговорення бекапів.")
        with book._store._lock:
            row_id = book._store._conn.execute("SELECT MAX(id) FROM transcripts").fetchone()[0]
            book._store._conn.execute("UPDATE transcripts SET ts = ? WHERE id = ?", (old_ts, row_id))
            book._store._conn.commit()
        book._store.log_user_turn("Сьогоднішнє обговорення релізу.")

        today_res = await book.search_sessions(when="today")
        today_texts = [m["text"] for m in today_res["messages"]]
        assert "Сьогоднішнє обговорення релізу." in today_texts
        assert "Старе обговорення бекапів." not in today_texts

        # Also check Ukrainian, relative days, and ISO date formats do not raise AttributeError.
        yest_res = await book.search_sessions(when="yesterday")
        assert yest_res["mode"] == "search"
        uk_yest_res = await book.search_sessions(when="вчора")
        assert uk_yest_res["mode"] == "search"
        week_res = await book.search_sessions(when="7d")
        assert len(week_res["messages"]) >= 2
        iso_res = await book.search_sessions(when=datetime.fromtimestamp(today_ts).strftime("%Y-%m-%d"))
        assert "Сьогоднішнє обговорення релізу." in [m["text"] for m in iso_res["messages"]]
    finally:
        book.close()
