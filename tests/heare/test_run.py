"""The terminal: direct shell skill on this machine, caps, timeouts, and refused commands."""

from __future__ import annotations

import asyncio
import sys

import pytest

from heare import native_hands
from heare.native_hands import refused


async def test_a_command_runs_and_says_its_exit():
    ok, said = await native_hands.run_direct_skill({"command": "echo hi"})
    assert ok is True
    assert "$ echo hi" in said and "hi" in said and "exit 0" in said


async def test_a_failing_command_keeps_its_code():
    ok, said = await native_hands.run_direct_skill({"command": "false"})
    assert ok is True
    assert said.endswith("exit 1") and "hi" not in said


async def test_the_folder_is_where_it_runs(tmp_path):
    ok, said = await native_hands.run_direct_skill({"command": "pwd", "cwd": str(tmp_path)})
    assert ok is True
    assert str(tmp_path.resolve()) in said


async def test_a_folder_that_is_not_there_is_said_so():
    ok, said = await native_hands.run_direct_skill(
        {"command": "pwd", "cwd": "/no/such/folder/here"}
    )
    assert ok is False
    assert said.startswith("Failed: no such folder")


async def test_a_command_that_hangs_is_stopped():
    started = asyncio.get_running_loop().time()
    ok, said = await native_hands.run_direct_skill({"command": "sleep 5", "timeout": 1})
    assert ok is False
    assert said.startswith("Failed: no end in 1 s")
    assert asyncio.get_running_loop().time() - started < 3


async def test_too_much_output_is_cut():
    ok, said = await native_hands.run_direct_skill(
        {"command": f"{sys.executable} -c \"print(chr(120)*40000)\""}
    )
    assert ok is True
    assert "… cut" in said and len(said) < native_hands.OUTPUT_CHARS + 200


@pytest.mark.parametrize("command", [
    "sudo ls", "sudoedit /etc/hosts", "doas rm x", "security dump-keychain",
    "launchctl list", "csrutil disable", "spctl --master-disable",
    "diskutil eraseDisk JHFS+ x disk2", "rm -rf /", "rm -fr / --no-preserve-root",
    "cat ~/.heare/machine/api_token", "cat $HOME/.ssh/id_rsa",
])
def test_never_run(command):
    assert refused(command)


@pytest.mark.parametrize("command", [
    "ls -la", "brew install htop", "open -a Safari", "defaults read com.apple.dock",
    "osascript -e 'tell app \"Finder\" to activate'", "rm -rf ./build",
])
def test_everything_else_is_allowed(command):
    assert refused(command) == ""


async def test_a_refused_command_does_not_run(tmp_path):
    mark = tmp_path / "mark"
    ok, said = await native_hands.run_direct_skill({"command": f"touch {mark}; sudo ls"})
    assert ok is False
    assert said.startswith("Not done: sudo") and not mark.exists()


async def test_the_shell_carries_no_keys(monkeypatch):
    monkeypatch.setenv("HEARE_TEST_KEY", "sk-secret")
    ok, said = await native_hands.run_direct_skill({"command": "env"})
    assert ok is True
    assert "HEARE_TEST_KEY" not in said
    assert "PATH=/opt/homebrew/bin" in said


def test_native_skills_carry_tier_and_approval():
    meta = {s["name"]: (s.get("tier"), s.get("approval"))
            for s in native_hands._NATIVE_SKILLS}
    assert meta == {
        "verify": ("exec", "brain"),
        "review": ("write", "brain"),
        "read_file": ("read", "brain"),
        "list_dir": ("read", "brain"),
        "grep": ("read", "brain"),
        "glob": ("read", "brain"),
        "git_diff": ("read", "brain"),
        "write_file": ("write", "brain"),
        "edit_file": ("write", "brain"),
        "apply_patch": ("write", "brain"),
        "run": ("exec", "brain"),
    }


async def test_the_brain_gate_asks_with_detail_and_remembers_the_scope(tmp_path):
    from heare import brain
    from heare.config import Settings

    settings = Settings(
        path=tmp_path / "config.toml",
        identity_file=tmp_path / "settings" / "identity.json",
        db_path=tmp_path / "heare.db",
        memory_dir=tmp_path / "memory",
        events_dir=tmp_path / "events",
        intents_path=tmp_path / "reminders.json",
        parts_dir=tmp_path / "parts",
    )
    subject = brain.Brain(settings)

    async def permission():
        for _ in range(200):
            open_ask = subject.core.state.permission
            if open_ask is not None:
                return open_ask
            await asyncio.sleep(0.01)
        raise AssertionError("the gate never asked")

    try:
        class _Bodies:
            def skilled(self):
                return {"native-hands@host": {
                    "name": "native hands", "skills": native_hands._NATIVE_SKILLS}}

        subject.bodies = _Bodies()
        subject._toolbox.verbs()
        gate = subject._chat._runtime._approval_gate

        # A non-restricted read is free: the loop never calls the gate.
        loop = subject._chat._runtime
        assert loop._needs_approval("mcp__native_hands__read_file") is False
        assert loop._needs_approval("schedule_wakeup") is False
        assert loop._needs_approval("merge") is True

        # A merge is consent: the card names the repo, branch, commit and check.
        merge = asyncio.create_task(gate("merge", {
            "repo": "/tmp/repo", "sha": "abc1234", "target": "main",
            "check": "make check", "reviewed": "abc1234"}))
        ask = await permission()
        assert ask.tier == "exec"
        assert "repo=/tmp/repo" in ask.detail
        assert "target=main" in ask.detail
        assert "sha=abc1234" in ask.detail
        assert "check=make check" in ask.detail
        subject.core.permit(ask.id, False)
        assert (await merge)[0] is False

        # The whole command reaches the secret test and the grant key, not 120 chars.
        long_one = "a" * 130 + " --one"
        long_two = "a" * 130 + " --two"
        detail_one = brain._gate_detail("mcp__native_hands__run", {"command": long_one})
        detail_two = brain._gate_detail("mcp__native_hands__run", {"command": long_two})
        assert detail_one != detail_two
        assert "id_rsa" in brain._gate_detail(
            "mcp__native_hands__run", {"command": "a" * 130 + " ~/.ssh/id_rsa"})

        run = asyncio.create_task(gate("mcp__native_hands__run", {"command": "echo hi"}))
        ask = await permission()
        assert ask.tier == "exec" and ask.detail == "echo hi"
        subject.core.permit(ask.id, True, "session")
        allowed, _ = await run
        assert allowed is True

        # The session grant covers only the exact command shown.
        later = asyncio.create_task(
            gate("mcp__native_hands__run", {"command": "echo bye"}))
        ask = await permission()
        assert ask.tier == "exec" and ask.detail == "echo bye"
        subject.core.permit(ask.id, False)
        assert (await later)[0] is False

        write = asyncio.create_task(gate(
            "mcp__native_hands__write_file",
            {"path": "~/notes.txt", "content": "hello"},
        ))
        ask = await permission()
        assert ask.tier == "write" and "~/notes.txt" in ask.detail
        subject.core.permit(ask.id, True, "task")
        assert (await write)[0] is True

        # A restricted read always asks, even though reads are otherwise free.
        secret = asyncio.create_task(gate(
            "mcp__native_hands__read_file", {"path": "~/.ssh/id_rsa"}))
        ask = await permission()
        assert "id_rsa" in ask.detail
        subject.core.permit(ask.id, False)
        assert (await secret)[0] is False
    finally:
        subject.memory.close()


async def test_child_gate_respects_auto_mode_and_toolbox_tier(tmp_path):
    from heare import brain
    from heare.config import Settings

    settings = Settings(
        path=tmp_path / "config.toml",
        identity_file=tmp_path / "settings" / "identity.json",
        db_path=tmp_path / "heare.db",
        memory_dir=tmp_path / "memory",
        events_dir=tmp_path / "events",
        intents_path=tmp_path / "reminders.json",
        parts_dir=tmp_path / "parts",
        executor_mode="normal",
    )
    subject = brain.Brain(settings)
    try:
        class _Bodies:
            def skilled(self):
                return {"native-hands@host": {
                    "name": "native hands", "skills": native_hands._NATIVE_SKILLS}}

        subject.bodies = _Bodies()
        subject._toolbox.verbs()

        captured: list[tuple[str, str, str]] = []

        async def fake_ask_child(what: str, detail: str, tier: str = "write") -> tuple[bool, str]:
            captured.append((what, detail, tier))
            return True, ""

        subject.core.ask_child = fake_ask_child  # type: ignore[method-assign]
        allowed, _ = await subject._child_gate(
            "mcp__native_hands__write_file", {"path": "/tmp/a.txt", "content": "hi"}
        )
        assert allowed is True
        assert captured == [("write_file", "/tmp/a.txt", "write")]

        captured.clear()
        subject.settings.executor_mode = "auto"
        allowed_auto, reason_auto = await subject._child_gate(
            "mcp__native_hands__run", {"command": "echo hi"}
        )
        assert (allowed_auto, reason_auto) == (True, "auto")
        assert captured == []
    finally:
        subject.memory.close()


async def test_background_loop_interrupt_stops_without_announcing_and_announce_is_verbatim(
    tmp_path, monkeypatch
):
    from heare import brain
    from heare.config import Settings
    from heare.core import Message
    from heare.reactive.loops import LoopSpec

    mode = {"kind": "interrupt"}

    class _FakeAgentLoop:
        def __init__(self, settings_arg, **kwargs) -> None:
            pass

        async def run(self, messages, verbs, **kwargs):
            if mode["kind"] == "interrupt":
                yield {"type": "delta", "text": "Wait, I need permission."}
                yield {"type": "interrupt", "payload": {"tool": "mcp__native_hands__run"}}
            else:
                yield {"type": "delta", "text": "Finished work."}

    monkeypatch.setattr("heare.reactive.agent.loop.AgentLoop", _FakeAgentLoop)

    settings = Settings(
        path=tmp_path / "config.toml",
        identity_file=tmp_path / "settings" / "identity.json",
        db_path=tmp_path / "heare.db",
        memory_dir=tmp_path / "memory",
        events_dir=tmp_path / "events",
        intents_path=tmp_path / "reminders.json",
        parts_dir=tmp_path / "parts",
    )
    subject = brain.Brain(settings)
    try:
        heard: list[Message] = []
        monkeypatch.setattr(subject.core, "hear", lambda msg: heard.append(msg))
        subject.core.history.append({"role": "user", "content": "Fix the failing test"})
        spec = LoopSpec(
            name="observer",
            description="announcing background loop",
            system_prompt="Observe and report.",
            toolset="research",
            announce=True,
        )

        res_int = await subject.loops.trigger_once(spec)
        assert res_int is None
        assert heard == []
        recent = subject._run_store().recent(limit=1)
        assert len(recent) == 1 and recent[0].state == "stopped"

        mode["kind"] = "done"
        res_done = await subject.loops.trigger_once(spec)
        assert res_done == "Finished work."
        assert len(heard) == 1
        assert heard[0].text == "Finished work."
        assert heard[0].channel == "loops"
        assert heard[0].person is False
        assert heard[0].verbatim is True
    finally:
        subject.memory.close()
