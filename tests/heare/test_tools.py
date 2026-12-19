"""The toolbox: which abilities are offered, and what each one says."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from heare.core.state import State
from heare.jobs import JobStore
from heare.reactive.tools import Toolbox

from tests.heare.fakes import Notebook
from tests.heare.plugin_support import ChatStub, boot_plugin_features


async def _boot_tools(box: Toolbox, tmp_path: Path, *,
                      memory: Notebook | None = None,
                      jobs: JobStore | None = None,
                      names: tuple[str, ...] | None = None,
                      services: dict | None = None) -> None:
    if names is None:
        names = ("web", "send_message", "speak")
        if memory is not None:
            names = names + ("session_search",)
    built_services = {"chat": ChatStub()}
    if memory is not None:
        built_services["memory"] = memory
    if jobs is not None:
        built_services["jobs"] = jobs
    built_services.update(services or {})
    await boot_plugin_features(box, tmp_path, names, built_services)


def _toolbox() -> Toolbox:
    return Toolbox()


class _ShowService:
    async def show(self, arguments: dict) -> str:
        return "Shown."


class _SkillsService:
    def __init__(self, root: Path) -> None:
        self._root = root

    async def run(self, arguments: dict) -> str:
        from heare.reactive.tools import skills

        return await skills.run(self._root, arguments)


async def test_recall_is_offered_only_with_memory(tmp_path):
    notebook = Notebook()
    with_memory = _toolbox()
    await _boot_tools(with_memory, tmp_path, memory=notebook)
    assert "session_search" in with_memory.verbs()
    assert "session_search" not in _toolbox().verbs()


async def test_acknowledging_names_the_verbs_that_only_acknowledge(tmp_path):
    box = _toolbox()
    await boot_plugin_features(box, tmp_path, ("show",), {"show": _ShowService()})
    assert box.acknowledging() == {"show"}


async def test_acknowledging_verbs_do_not_require_consent_gate(tmp_path):
    store = JobStore(tmp_path / "jobs.json")
    box = _toolbox()
    await boot_plugin_features(
        box,
        tmp_path,
        ("show", "cron"),
        {"show": _ShowService(), "jobs": store},
    )
    assert box.gate_required("cron") is False
    assert box.gate_required("show") is False


async def test_read_only_names_the_verbs_that_change_nothing(tmp_path):
    store = JobStore(tmp_path / "jobs.json")
    notebook = Notebook()
    box = _toolbox()
    await _boot_tools(
        box,
        tmp_path,
        memory=notebook,
        jobs=store,
        names=("web", "session_search", "cron"),
    )
    assert box.read_only("session_search") is True
    assert box.read_only("cron") is False

    assert box.lookup("session_search") is True
    assert box.lookup("web_search") is True
    assert box.lookup("cron") is True


async def test_cron_is_offered_only_with_jobs(tmp_path):
    assert "cron" not in _toolbox().verbs()
    store = JobStore(tmp_path / "jobs.json")
    with_jobs = _toolbox()
    await boot_plugin_features(with_jobs, tmp_path, ("cron",), {"jobs": store})
    assert "cron" in with_jobs.verbs()


async def test_recall_returns_the_memorys_answer(tmp_path):
    notebook = Notebook(found="Ти казав про це вчора.")
    box = _toolbox()
    await _boot_tools(box, tmp_path, memory=notebook)

    spoken = await box.verbs()["session_search"][1](
        {"query": "файл", "when": "вчора"}
    )

    assert spoken == "Ти казав про це вчора."
    assert notebook.recalled == [("файл", "вчора")]


class _Bodies:
    def __init__(self, skilled: dict, answer: dict | None = None) -> None:
        self._skilled = skilled
        self.answer = answer or {"ok": True, "result": "22.5 °C"}
        self.called: list[tuple] = []

    def skilled(self) -> dict:
        return self._skilled

    async def call(self, pid: str, name: str, args: dict) -> dict:
        self.called.append((pid, name, args))
        return self.answer


_KITCHEN = {"kitchen@mac": {"name": "кухня", "skills": [
    {"name": "temp", "effect": "read"}, {"name": "on", "effect": "change"}]}}


def _with(bodies) -> Toolbox:
    return Toolbox(bodies=lambda: bodies)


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
        await asyncio.to_thread(subprocess.run, ["git", *args], cwd=repo, check=True)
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
    from heare import native_hands

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=Eval", "-c", "user.email=eval@example.com",
                  "commit", "-q", "-m", "seed"]):
        await asyncio.to_thread(subprocess.run, ["git", *args], cwd=repo, check=True)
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


async def test_toolsets_separate_voice_research_work_and_fail_closed(tmp_path):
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
    notebook = Notebook()
    box = Toolbox(
        bodies=lambda: bodies,
        profile=Profile(tmp_path / "profile"),
        facts=SQLiteFacts(tmp_path / "heare.db"),
    )
    await _boot_tools(
        box,
        tmp_path,
        memory=notebook,
        jobs=JobStore(tmp_path / "jobs.json"),
        names=("web", "send_message", "speak", "session_search",
               "memory", "skills", "cron"),
        services={
            "memory_tool": box._memory_tool,
            "skills": _SkillsService(tmp_path / "skills"),
        },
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
        "memory",
        "cron",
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
        bodies=lambda: bodies,
    )
    delegate_root = tmp_path / "delegate"
    delegate_root.mkdir()
    await boot_plugin_features(
        box_with_delegate,
        delegate_root,
        ("delegate",),
        {"delegate": SimpleNamespace(run=_fake_delegate)},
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
    notebook = Notebook()
    box = Toolbox(bodies=lambda: bodies)
    await _boot_tools(box, tmp_path, memory=notebook)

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
