"""The brain's own loops: a bad setting must not take the brain down."""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time

import pytest

from heare import brain, sleep
from heare.config import Settings
from heare.core import Message, i18n
from tests.heare.fakes import Page, Script


def _settings(tmp_path, **overrides) -> Settings:
    return Settings(
        path=tmp_path / "config.toml",
        identity_file=tmp_path / "settings" / "identity.json",
        db_path=tmp_path / "heare.db",
        memory_dir=tmp_path / "memory",
        events_dir=tmp_path / "events",
        intents_path=tmp_path / "reminders.json",
        parts_dir=tmp_path / "parts",
        **overrides,
    )


async def _settle(core) -> None:
    for _ in range(500):
        await asyncio.sleep(0.01)
        if core.settled:
            return
    raise AssertionError("the core never settled")


async def test_a_language_switch_changes_words_and_judge_without_a_restart(tmp_path):
    settings = _settings(tmp_path)
    settings.set("language", "en")
    subject = brain.Brain(settings)
    model = Script()
    subject.core.model = model
    page = Page()
    subject.core.add_output(page)
    running = asyncio.create_task(subject.core.run())
    try:
        assert subject.core.words.is_halt("стоп") is False
        assert subject.core.words.consent("так") is None
        assert "not addressing you by name" in subject.core.judge

        settings.set("language", "uk")

        assert subject.core.words.is_halt("стоп") is True
        assert subject.core.words.consent("так") is True
        assert "Котра зараз година" in subject.core.judge

        subject.core.hear(Message(text="стоп", channel="page"))
        await _settle(subject.core)
        assert page.said[-1].startswith("Добре")
        assert model.asked == []

        model.will_say("SILENT")
        subject.core.hear(Message(
            text="Котра зараз година?", channel="page", addressed=False))
        await _settle(subject.core)
        assert "Котра зараз година" in model.asked[-1][0]["content"]
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        subject.memory.close()
        i18n.choose(lambda: "en")


async def test_a_bad_review_hour_does_not_kill_the_brain(tmp_path, monkeypatch, caplog):
    path = tmp_path / "config.toml"
    settings = Settings(path=path)
    with pytest.raises(ValueError):
        settings.set("review_hour", 25)
    assert settings.review_hour == 4

    path.write_text("review_hour = 25\n", encoding="utf-8")
    settings = Settings(path=path, memory_dir=tmp_path / "memory")
    noon = datetime.combine(date.today(), time(hour=12)).timestamp()
    monkeypatch.setattr(sleep.clock, "time", lambda: noon)

    class Loop:
        def __init__(self) -> None:
            self._settings = settings
            self.calls = 0

        async def review_once(self):
            self.calls += 1
            return sleep.ReviewRun(already=True)

    loop = Loop()
    with caplog.at_level(logging.WARNING, logger="heare.sleep"):
        task = asyncio.create_task(sleep.Sleep.run_review(loop))
        await asyncio.sleep(0.05)
        assert not task.done()
        assert loop.calls >= 1
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert any("review_hour" in record.message for record in caplog.records)


async def test_announce_delegate_strips_markdown_for_tts(tmp_path):
    raw = (
        "### Task 1: Check `foo_bar`\n"
        "- **Status**: *done* — see [report](https://example.com)\n"
        "```python\nprint('hi')\n```\n"
        "> All tests passed."
    )
    spoken = brain._plain_speech(raw)
    assert "#" not in spoken
    assert "**" not in spoken
    assert "`" not in spoken
    assert "https://example.com" not in spoken
    assert "foo_bar" in spoken
    assert "Status: done" in spoken
    assert "see report" in spoken
    assert "All tests passed." in spoken

    settings = _settings(tmp_path)
    subject = brain.Brain(settings)
    try:
        await subject._delegator._announce("research", raw)
        queued = subject.core._quiet.get_nowait()
        assert queued.verbatim is True
        assert queued.channel == "loops"
        assert queued.text == spoken
    finally:
        subject.memory.close()


async def test_slash_skill_expands_into_user_turn(tmp_path):
    settings = _settings(tmp_path)
    subject = brain.Brain(settings)
    try:
        skill_file = subject._skills_dir / "deploy" / "SKILL.md"
        skill_file.parent.mkdir(parents=True, exist_ok=True)
        skill_file.write_text(
            "---\nname: deploy\ndescription: Ship a build\n---\n\nRun `make check` first.\n",
            encoding="utf-8",
        )

        subject.core.hear(Message(text="/deploy staging", channel="page"))
        msg = subject.core._person.get_nowait()
        assert "[skill: deploy]" in msg.text
        assert "Run `make check` first." in msg.text
        assert msg.text.endswith("staging")

        subject.core.hear(Message(text="/unknown arg", channel="page"))
        unknown = subject.core._person.get_nowait()
        assert unknown.text == "/unknown arg"
    finally:
        subject.memory.close()


async def test_slash_learn_expands_into_skill_distillation_prompt(tmp_path):
    settings = _settings(tmp_path)
    subject = brain.Brain(settings)
    try:
        subject.core.hear(Message(text="/learn docker build", channel="page"))
        msg = subject.core._person.get_nowait()
        assert "[slash command /learn]" in msg.text
        assert "docker build" in msg.text
        assert "skills" in msg.text
    finally:
        subject.memory.close()


async def test_brain_prompt_renders_skills_index_up_to_1500_chars(tmp_path):
    settings = _settings(tmp_path)
    subject = brain.Brain(settings)
    try:
        for idx in range(10):
            skill_file = subject._skills_dir / f"skill-{idx:02d}" / "SKILL.md"
            skill_file.parent.mkdir(parents=True, exist_ok=True)
            skill_file.write_text(
                f"---\nname: skill-{idx:02d}\ndescription: {'x' * 60}\n---\n\nBody {idx}\n",
                encoding="utf-8",
            )
        prompt = await subject.core.system()
        assert "[local skills]" in prompt
        # 10 entries * ~70 chars is ~700 chars — well above the old 256-char cap.
        assert "skill-00:" in prompt
        assert "skill-09:" in prompt
    finally:
        subject.memory.close()
