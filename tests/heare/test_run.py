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
        "read_file": ("read", "none"),
        "list_dir": ("read", "none"),
        "grep": ("read", "none"),
        "glob": ("read", "none"),
        "git_diff": ("read", "none"),
        "write_file": ("write", "brain"),
        "edit_file": ("write", "brain"),
        "apply_patch": ("write", "brain"),
        "run": ("exec", "brain"),
    }


async def test_the_brain_gate_names_the_tier_and_what_is_allowed(tmp_path):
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
    try:
        class _Bodies:
            def skilled(self):
                return {"native-hands@host": {
                    "name": "native hands", "skills": native_hands._NATIVE_SKILLS}}

        subject.bodies = _Bodies()
        subject._toolbox.verbs()
        gate = subject._chat._runtime._approval_gate

        allowed, reason = await gate("mcp__native_hands__run", {"command": "echo hi"})
        assert allowed is False
        assert "exec" in reason and "echo hi" in reason

        allowed, reason = await gate(
            "mcp__native_hands__write_file",
            {"path": "~/notes.txt", "content": "hello"},
        )
        assert allowed is False
        assert "write" in reason and "~/notes.txt" in reason
    finally:
        subject.memory.close()
