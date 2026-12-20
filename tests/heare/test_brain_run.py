"""The brain's own loops: a bad setting must not take the brain down."""

from __future__ import annotations

import asyncio

from heare import brain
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


async def test_brain_seeds_daily_review_job(tmp_path):
    settings = _settings(tmp_path, review_hour=6, review_enabled=True)
    subject = brain.Brain(settings)
    try:
        job = subject.jobs.store.get("daily-review")
        assert job is not None
        assert job.name == "Daily review"
        assert job.schedule == "0 6 * * *"
        assert job.deliver == "silent"
        assert job.toolset == "review"
        assert job.enabled is True
        assert "session_search" in job.prompt
    finally:
        subject.memory.close()

    # Existing daily-review job is preserved on restart.
    subject.jobs.store.update("daily-review", schedule="0 9 * * *", enabled=False)
    restarted = brain.Brain(_settings(tmp_path, review_hour=4, review_enabled=True))
    try:
        kept = restarted.jobs.store.get("daily-review")
        assert kept is not None
        assert kept.schedule == "0 9 * * *"
        assert kept.enabled is False
    finally:
        restarted.memory.close()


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


async def test_daily_review_job_runs_with_review_context_and_skills_visible(tmp_path, monkeypatch):
    from pathlib import Path

    from heare.plugin_host import PluginHost
    from heare.kernel import Kernel
    from heare.kernel.adapters import AllowAll, MemoryBackend
    from heare.reactive.tools import skills as skills_tool
    from tests.heare.test_plugin_host import _PartsStub, _SessionsStub

    seen_tools: list[set[str]] = []
    seen_bg_review: list[bool] = []

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        seen_tools.append({t["function"]["name"] for t in (tools or [])})
        seen_bg_review.append(skills_tool.is_background_review())
        yield {"type": "delta", "text": "NO_REPLY"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    settings = _settings(tmp_path, deepseek_api_key="test-key", review_enabled=True)
    subject = brain.Brain(settings)
    kernel = Kernel(
        backend=MemoryBackend(),
        approver=AllowAll(),
        services={
            "chat": subject._plugin_chat,
            "memory": subject.memory,
            "memory_tool": subject._plugin_memory,
            "skills": subject._plugin_skills,
            "show": subject._plugin_show,
            "delegate": subject._plugin_delegate,
            "jobs": subject.jobs,
            "sessions": _SessionsStub(),
            "parts": _PartsStub(),
            "settings": settings,
            "runs": subject._run_store(),
        },
    )
    host = PluginHost(kernel, subject.features, subject._toolbox)
    try:
        plugins_dir = (
            Path(__file__).resolve().parents[2]
            / "packages" / "heare" / "heare" / "plugins"
        )
        await host.boot(plugins_dir=plugins_dir)
        ran = await subject.review_now()
        assert ran is not None
        assert ran.last_status == "ok"
        assert ran.last_error == ""
        assert seen_bg_review == [True]
        assert seen_tools == [{"memory", "skills", "session_search"}]
        assert skills_tool.is_background_review() is False
    finally:
        host.close()
        await kernel.stop()
        subject.memory.close()


async def test_non_review_job_wires_child_approval_gate(tmp_path, monkeypatch):
    from heare.reactive.agent.loop import AgentLoop

    captured_gates: list[object] = []
    orig_init = AgentLoop.__init__

    def spy_init(self, *args, **kwargs):
        captured_gates.append(kwargs.get("approval_gate"))
        orig_init(self, *args, **kwargs)

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        yield {"type": "delta", "text": "job done"}

    monkeypatch.setattr(AgentLoop, "__init__", spy_init)
    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    settings = _settings(tmp_path, deepseek_api_key="test-key")
    subject = brain.Brain(settings)
    try:
        subject.jobs.store.create(
            id="work-job",
            name="Work",
            schedule="every 1h",
            prompt="Check repo",
            toolset="work",
            deliver="silent",
        )
        ran = await subject.jobs.run_job("work-job")
        assert ran is not None
        assert ran.last_status == "ok"
        assert captured_gates[-1] == subject._child_gate
    finally:
        subject.memory.close()


async def test_plugin_approver_follows_executor_mode_and_asks_when_needed(tmp_path):
    from types import SimpleNamespace

    settings = _settings(tmp_path)
    settings.set("executor_mode", "auto")
    subject = brain.Brain(settings)
    request = SimpleNamespace(
        capability="hands.write_file",
        owner="hands",
        effect="change",
        args={"path": "/tmp/example.py"},
    )
    try:
        assert await subject._allow_plugin(request) is True

        settings.set("executor_mode", "normal")
        asked: list[tuple[str, str, str]] = []

        async def fake_ask(what: str, detail: str, tier: str) -> tuple[bool, str]:
            asked.append((what, detail, tier))
            return True, ""

        subject.core.ask_action = fake_ask
        assert await subject._allow_plugin(request) is True
        assert asked == [
            ("hands.write_file", "/tmp/example.py", "write")
        ]
    finally:
        subject.memory.close()
