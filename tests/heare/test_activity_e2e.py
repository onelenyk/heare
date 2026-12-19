"""Reminders, end to end: the real stores, scheduler and core; fake parts.

Everything below the model is the production stack over a temporary
root — ``Book``, ``Journal``, ``JobStore``, ``Toolbox``, ``JobScheduler`` and
``Core`` — with only the model and the parts standing in. The scheduler is
not left running: each delivery is a ``tick`` the test makes itself, so
the scenario never waits on a tick and never touches the clock's zone.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from heare.core import Core, Message
from heare.jobs import Job, JobScheduler, JobStore
from heare.reactive.agent.language import uk
from heare.memory.book import Book
from heare.memory.journal import Journal
from heare.reactive.tools import Toolbox

from tests.heare.fakes import Line, Page, Says, Script
from tests.heare.plugin_support import boot_plugin_features

NOON = datetime(2026, 10, 22, 12, 0).timestamp()


@dataclass
class Rig:
    model: Script
    journal: Journal
    book: Book
    store: JobStore
    scheduler: JobScheduler
    core: Core
    page: Page
    clock: dict[str, float]
    _task: asyncio.Task
    plugin_host: object | None = None
    plugin_kernel: object | None = None

    async def settled(self, timeout: float = 3.0) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            await asyncio.sleep(0.02)
            if self.core.settled:
                return
        raise AssertionError("the core never settled")

    async def say(self, text: str, timeout: float = 3.0) -> None:
        self.core.hear(Message(text=text, channel="text"))
        await self.settled(timeout)

    async def deliver(self, timeout: float = 3.0) -> None:
        """Run due scheduled jobs, as the background loop would."""
        await self.scheduler.tick()
        await self.settled(timeout)

    async def close(self) -> None:
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        if self.plugin_host is not None:
            self.plugin_host.close()
        if self.plugin_kernel is not None:
            await self.plugin_kernel.stop()
        self.book.close()


async def build_rig(root: Path) -> Rig:
    from heare.reactive.agent.chat import Chat

    clock = {"t": NOON}
    journal = Journal(root / "events")
    book = Book(root / "heare.db", profile_dir=root / "memory", journal=journal)
    store = JobStore(root / "jobs.json", now=lambda: clock["t"])
    model = Script()

    class _FakeSettings:
        llm_provider = "deepseek"
        deepseek_api_key = "test-key"
        deepseek_model = "deepseek-chat"
        deepseek_base_url = "https://api.deepseek.com/v1"

    async def deliver_job(job: Job, text: str) -> None:
        channel = "voice" if job.deliver == "voice" else "loops"
        core.hear(Message(text=text, channel=channel, person=False, verbatim=True))

    scheduler = JobScheduler(store, deliver_fn=deliver_job, now=lambda: clock["t"])
    toolbox = Toolbox()
    plugin_host, plugin_kernel = await boot_plugin_features(
        toolbox, root, ("cron",), {"jobs": scheduler}
    )
    chat = Chat(_FakeSettings(), tools=toolbox)

    async def prompt() -> str:
        return "Ти heare."

    core = Core(
        chat, memory=book, names=frozenset({"дока"}), words=uk, prompt=prompt
    )
    line, page = Line(), Page()
    core.add_input(line)
    core.add_output(page)
    core.attach_tools(toolbox)
    task = asyncio.create_task(core.run())
    return Rig(
        model, journal, book, store, scheduler, core, page, clock, task,
        plugin_host=plugin_host, plugin_kernel=plugin_kernel,
    )


async def test_a_reminder_is_set_listed_cancelled_and_delivered(tmp_path, monkeypatch):
    rig = await build_rig(tmp_path)

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        async for ev in rig.model.reply(messages, tools or []):
            yield ev

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    try:
        # 1. The model calls cron; the toolbox holds it through JobStore.
        rig.model.will_say(
            Says(text="", calls=(
                ("cron", {
                    "action": "create",
                    "name": "подзвонити мамі",
                    "schedule": "every 10m",
                    "prompt": "Нагадування: подзвонити мамі",
                    "no_agent": True,
                    "deliver": "voice",
                    "repeat_left": 1,
                }),
            )),
            Says("Гаразд."),
        )
        await rig.say("Нагадай через 10 хвилин подзвонити мамі")

        assert rig.page.said[-1].strip() == "Гаразд."
        [reminder] = rig.store.list()
        assert reminder.name == "подзвонити мамі"
        assert reminder.next_run_at == rig.clock["t"] + 600

        # 2. cron(list) is a lookup: the core runs it and asks again
        #    with the tool turn in front of the model, all in one say.
        rig.model.will_say(
            Says(calls=(("cron", {"action": "list"}),)),
            Says("У тебе одне нагадування."),
        )
        await rig.say("Що ти тримаєш у голові?")

        assert len(rig.model.asked) == 4
        follow_up = rig.model.asked[-1]
        tool = next(m for m in follow_up if m["role"] == "tool")
        assert "подзвонити мамі" in tool["content"]
        assert reminder.id in tool["content"]
        assert rig.page.said[-1].strip() == "У тебе одне нагадування."

        # 3. Removing changes something locally; its answer is fed back.
        rig.model.will_say(
            Says(calls=(
                ("cron", {"action": "remove", "id": reminder.id}),
            )),
            Says("Скасував."),
        )
        await rig.say("Скасуй це нагадування")

        assert rig.page.said[-1].strip() == "Скасував."
        assert rig.store.list() == []

        # 4. A second reminder, this time due in five minutes.
        rig.model.will_say(
            Says(text="", calls=(
                ("cron", {
                    "action": "create",
                    "name": "випити води",
                    "schedule": "every 5m",
                    "prompt": "Нагадування: випити води",
                    "no_agent": True,
                    "deliver": "voice",
                    "repeat_left": 1,
                }),
            )),
            Says("Гаразд."),
        )
        await rig.say("Нагадай через 5 хвилин випити води")

        [water] = rig.store.list()
        assert water.name == "випити води"

        # 5. Let five minutes pass and tick the scheduler: it
        #    speaks the reminder verbatim and the journal keeps those words.
        rig.clock["t"] += 300
        await rig.deliver()

        assert rig.page.said[-1].strip() == "Нагадування: випити води"
        assert water.enabled is False
        assert rig.journal.tail_messages()[-1]["content"] == (
            "Нагадування: випити води"
        )
    finally:
        await rig.close()
