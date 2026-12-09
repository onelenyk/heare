"""An agent as an executor, against an omp process that speaks the protocol
and does nothing. What is tested is everything between the core and the wire."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from heare.reach import agents, omp
from heare.reach.agents import Agent, Known, installed

FAKE = [sys.executable, str(Path(__file__).with_name("fake_omp.py"))]
# Every task here starts a real process in a child. A loaded runner makes
# that slow; the wait must be about correctness, not about speed.
WAIT_S = 60.0
KNOWN = Known("fake", sys.executable, tuple(FAKE), "нічого не робить")


def test_only_agents_that_are_installed_are_offered():
    assert all(k.name == "omp" for k in installed())


class _Desk:
    follows = False

    def step(self, text: str) -> None:
        pass

    async def permit(self, what: str, kind: str = "change", detail: str = "") -> bool:
        return True

    async def ask(self, text: str) -> str:
        return "тут"


def test_a_tool_step_says_what_the_tool_is_doing():
    assert omp._tool_text({"toolName": "bash", "args": {"command": "ls ~/Downloads | wc -l"}}) \
        == "bash · ls ~/Downloads | wc -l"
    assert omp._tool_text({"toolName": "read", "args": {"path": "~/Downloads/a.txt"}}) \
        == "read · ~/Downloads/a.txt"
    assert omp._tool_text({"toolName": "bash", "args": {}}) == "bash"


def test_a_long_tool_step_is_cut_to_one_hundred_and_twenty():
    text = omp._tool_text({"toolName": "bash", "args": {"command": "x" * 200}})
    assert text.endswith("…")
    assert len(text) == 120


def test_a_command_is_said_without_its_environment():
    said = agents._what({"toolCall": {
        "kind": "execute",
        "rawInput": {"command": "export CI=true GIT_PAGER=cat ls ~/Downloads | wc -l"},
    }})
    assert "ls ~/Downloads" in said
    assert "CI=true" not in said


def test_a_long_command_is_cut_for_the_voice():
    said = agents._what({"toolCall": {"kind": "execute",
                                      "rawInput": {"command": "x" * 300}}})
    doing = agents._(agents.N_("run the command"))
    assert said.endswith("…")
    assert said.startswith(doing + " ")
    assert len(said) - len(doing) - 1 <= 60


def test_a_file_is_named_without_its_folders():
    said = agents._what({"toolCall": {
        "kind": "edit", "rawInput": {"file_path": "/Users/x/Documents/resume.pdf"},
    }})
    assert "resume.pdf" in said
    assert "/Users" not in said


def test_a_file_is_named_however_this_release_spells_it():
    said = agents._what({"toolCall": {
        "kind": "edit", "rawInput": {"filepath": "/Users/x/Documents/resume.pdf"},
    }})
    assert "resume.pdf" in said


def test_a_command_of_assignments_only_is_still_said():
    said = agents._what({"toolCall": {"kind": "execute",
                                      "rawInput": {"command": "A=1 B=2"}}})
    assert "A=1 B=2" in said
    long_said = agents._what({"toolCall": {
        "kind": "execute", "rawInput": {"command": f"A={'.' * 300}"},
    }})
    assert long_said.endswith("…")


def test_an_approval_becomes_the_tool_call_a_person_is_owed():
    request = omp._as_request({
        "method": "select", "title": "Allow tool: bash\nCommand: ls -la",
        "options": ["Approve", "Deny"],
    })
    call = request["toolCall"]
    assert call["kind"] == "execute"
    assert call["rawInput"] == {"command": "ls -la"}

    request = omp._as_request({
        "method": "select", "title": "Allow tool: write\nPath: /tmp/note.txt\nContent:\nhi",
        "options": ["Approve", "Deny"],
    })
    assert request["toolCall"]["kind"] == "edit"
    assert request["toolCall"]["rawInput"]["path"] == "/tmp/note.txt"


def test_a_model_is_split_the_way_omp_spells_it():
    assert omp.split_model("deepseek/deepseek-flash") == {
        "provider": "deepseek", "modelId": "deepseek-flash"}
    assert omp.split_model("no-provider") == {}


def test_installed_is_built_from_the_core_table(monkeypatch):
    monkeypatch.setattr(agents.runner, "detect", lambda: [
        {"type": "omp", "binary": "omp", "path": "/x/omp"},
    ])
    found = installed()
    assert [known.name for known in found] == ["omp"]
    assert found[0].command == ("omp", "--mode", "rpc", "--approval-mode", "write")


async def test_the_agents_own_plan_is_read_for_the_card(tmp_path):
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None)
    assert await agent.todo() == []  # no session yet
    await agent.run("зроби щось", _Desk())
    assert [step["content"] for step in await agent.todo()] == ["щось"]
    await agent.close()


async def test_work_that_goes_on_keeps_its_session_and_new_work_starts_clean(tmp_path):
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None)
    await agent.run("знайди найбільший файл", _Desk())
    first = agent.last_session

    await agent.run("видали його", _Desk(), resume=first)
    assert agent.last_session == first

    await agent.run("список покупок", _Desk())
    assert agent.last_session != first
    await agent.close()


async def test_what_the_task_changed_is_read_from_git(tmp_path):
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None)
    # A folder that is not a repository has no diff to tell.
    assert await agent.changes() == []
    await agent.close()


def test_staged_and_untracked_changes_are_part_of_the_diff(tmp_path):
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args],
                       check=True, capture_output=True, text=True)

    git("init")
    git("config", "user.email", "test@example.test")
    git("config", "user.name", "test")
    (tmp_path / "tracked.txt").write_text("one\n", encoding="utf-8")
    git("add", "tracked.txt")
    git("commit", "-m", "first")
    (tmp_path / "tracked.txt").write_text("one\ntwo\n", encoding="utf-8")
    (tmp_path / "staged.txt").write_text("new\n", encoding="utf-8")
    git("add", "staged.txt")
    (tmp_path / "untracked.txt").write_text("fresh\nline\n", encoding="utf-8")

    found = {item["file"]: item for item in agents._git_changes(tmp_path)}

    assert found["tracked.txt"]["additions"] == 1
    assert found["tracked.txt"]["deletions"] == 0
    assert found["staged.txt"]["additions"] == 1
    assert found["untracked.txt"]["additions"] == 2
    assert "+two" in found["tracked.txt"]["patch"]
    assert "+new" in found["staged.txt"]["patch"]
    assert "+fresh" in found["untracked.txt"]["patch"]


async def test_a_turn_waits_for_the_session_to_settle(tmp_path):
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None)
    started = time.monotonic()
    assert await agent.run("SETTLE now", _Desk()) == "Зроблено."
    assert time.monotonic() - started >= 0.9
    await agent.close()


async def test_a_long_turn_is_not_cut_by_the_command_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(omp, "CALL_S", 0.01)
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None)
    assert await agent.run("SLOW down", _Desk()) == "Зроблено."
    await agent.close()


async def test_the_hands_say_what_they_did_and_branch_from_it(tmp_path):
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None)
    await agent.run("зроби щось", _Desk())
    original = agent.last_session

    assert original in [item["id"] for item in await agent.recent()]
    assert await agent.branch() is True
    assert agent.last_session != original
    await agent.close()


async def test_who_weighs_an_action_follows_the_mode_and_sees_it_whole(tmp_path):
    for mode, kind in (("normal", "judge"), ("careful", "change")):
        agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None,
                      mode=mode)
        seen: list = []

        class Desk(_Desk):
            async def permit(self, what, kind="change", detail=""):
                seen.append((kind, json.loads(detail)))
                return True

        await agent.run("WRITE the note", Desk())
        assert [found[0] for found in seen] == [kind]
        action = seen[0][1]
        assert action["kind"] == "edit"
        assert action["rawInput"]["path"].endswith("note.txt")
        await agent.close()


async def test_in_auto_the_agent_is_never_stopped_to_ask(tmp_path):
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None,
                  mode="auto")
    asked: list[str] = []

    class Desk(_Desk):
        async def permit(self, what: str, kind: str = "change", detail: str = "") -> bool:
            asked.append(what)
            return False

    result = await agent.run("WRITE the note", Desk())
    assert asked == [] and "NOT done" not in result
    await agent.close()


async def test_a_question_of_the_agents_own_reaches_the_person(tmp_path):
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None)
    asked: list[str] = []

    class Desk(_Desk):
        async def ask(self, text: str) -> str:
            asked.append(text)
            return "у теку"

    result = await agent.run("ASK where", Desk())
    assert asked == ["Куди писати?"]
    assert "у теку" in result
    await agent.close()


def test_an_unknown_mode_falls_back_to_normal(tmp_path):
    assert Agent(KNOWN, home=tmp_path, mode="reckless").mode == "normal"


async def test_in_auto_still_the_never_list_is_denied(tmp_path):
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None,
                  mode="auto")
    asked: list[str] = []

    class Desk(_Desk):
        async def permit(self, what: str, kind: str = "change", detail: str = "") -> bool:
            asked.append(what)
            return True

    session = omp.Session(agent._agent or omp.Agent(
        name="x", on_permission=lambda *a: "allow"), "s")
    agent._desks[session.id] = Desk()
    for command in (
        "sudo rm -rf /",
        "/usr/bin/sudo id",
        "security find-generic-password -s heare",
        "/usr/bin/security find-internet-password",
        "defaults write com.apple.dock autohide -bool true",
        "bash -c 'sudo id'",
        "env sudo id",
        "xargs sudo id",
    ):
        verdict = await agent._decide(session, {"toolCall": {
            "kind": "execute", "title": "bash", "rawInput": {"command": command}}})
        assert verdict == "reject", command

    assert asked == []
    await agent.close()


async def test_a_killed_agent_is_detected_and_restarted(tmp_path):
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None)

    with pytest.raises(omp.OmpError):
        await agent.run("DIE now", _Desk())
    first = agent._agent
    assert first is not None and not first.alive

    assert await agent.run("зроби щось", _Desk()) == "Зроблено."
    assert agent._agent is not None and agent._agent is not first
    await agent.close()


async def test_an_error_turn_is_said_not_swallowed(tmp_path):
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None)

    with pytest.raises(omp.OmpError, match="No API key found"):
        await agent.run("ERROR now", _Desk())
    await agent.close()


async def test_login_opens_the_page_and_answers_with_the_key(tmp_path):
    opened: list[tuple[str, str]] = []

    async def on_open(url: str, instructions: str) -> None:
        opened.append((url, instructions))

    async def on_key(title: str, placeholder: str) -> str:
        return "sk-good"

    ok, detail = await omp.login(FAKE, "deepseek", None, on_open=on_open,
                                 on_key=on_key)

    assert ok is True and detail == "signed in"
    assert opened == [("https://example.test/keys", "Create your key at this page")]


async def test_login_says_so_when_the_key_is_refused(tmp_path):
    async def on_key(title: str, placeholder: str) -> str:
        return "sk-bad"

    ok, detail = await omp.login(FAKE, "deepseek", None, on_key=on_key)
    assert ok is False
    assert "API key validation failed" in detail


async def test_stop_cancels_a_running_command(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "STOP_GRACE_S", 0.2)
    monkeypatch.setattr(agents, "STOP_POLL_S", 0.02)
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None)

    class Desk(_Desk):
        stopped = False

        def step(self, text: str) -> None:
            self.stopped = True

    result = await asyncio.wait_for(agent.run("HANG forever", Desk()), WAIT_S)

    assert result == "Stopped."
    await agent.close()


async def test_a_rerun_of_the_harness_does_not_leak_a_child_process(tmp_path):
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None)
    assert await agent.run("зроби щось", _Desk()) == "Зроблено."
    inner = agent._agent
    assert inner is not None
    proc = inner._proc

    await agent.close()

    assert agent._agent is None
    assert proc is not None and proc.returncode is not None
    assert inner._reader is None
    assert await agent.run("зроби ще", _Desk()) == "Зроблено."
    second = agent._agent
    assert second is not None and second._proc is not None
    second_proc = second._proc
    await agent.close()
    assert second_proc.returncode is not None


async def _until(check, timeout: float = 10.0) -> None:
    """Wait for a child process frame to be handled; never about speed."""
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "the fake process never said it"
        await asyncio.sleep(0.02)


class _Steps(_Desk):
    def __init__(self) -> None:
        self.seen: list[str] = []

    def step(self, text: str) -> None:
        self.seen.append(text)


async def test_steer_and_follow_up_reach_the_running_turn(tmp_path):
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None)
    desk = _Steps()
    turn = asyncio.create_task(agent.run("HANG forever", desk))
    await _until(lambda: desk.seen)

    await agent.steer("use the cache")
    await agent.follow_up("then run the tests")
    await _until(lambda: any("steer · use the cache" in s for s in desk.seen)
                 and any("followup · then run the tests" in s for s in desk.seen))

    await agent._session.cancel()
    assert await asyncio.wait_for(turn, WAIT_S) == "Stopped."
    await agent.close()


async def test_abort_and_prompt_replaces_the_turn_that_is_running(tmp_path):
    agent = Agent(KNOWN, cwd=tmp_path, home=tmp_path, command=FAKE, env=None)
    desk = _Steps()
    turn = asyncio.create_task(agent.run("HANG forever", desk))
    await _until(lambda: desk.seen)

    await agent.abort_and_prompt("start over")
    await _until(lambda: any("interrupt · start over" in s for s in desk.seen))

    assert await asyncio.wait_for(turn, WAIT_S) == "Stopped."
    await agent.close()


async def test_turn_policy_modes_are_sent_to_the_process():
    sent: list[dict] = []

    def tap(direction: str, frame: dict) -> None:
        if direction == "out":
            sent.append(frame)

    agent = omp.Agent("fake", on_permission=lambda *_: "allow",
                      command=FAKE, tap=tap)
    await agent.start()
    try:
        session = await agent.session()
        await session.set_modes(steering="all", follow_up="one-at-a-time",
                                interrupt="immediate")
    finally:
        await agent.close()

    found = [(str(frame.get("type")), str(frame.get("mode")))
             for frame in sent if str(frame.get("type") or "").startswith("set_")]
    assert found == [
        ("set_steering_mode", "all"),
        ("set_follow_up_mode", "one-at-a-time"),
        ("set_interrupt_mode", "immediate"),
    ]


async def test_steering_without_a_turn_says_so(tmp_path):
    agent = Agent(KNOWN, home=tmp_path)

    with pytest.raises(omp.OmpError, match="no running session"):
        await agent.steer("x")
    with pytest.raises(omp.OmpError, match="no running session"):
        await agent.follow_up("x")
    with pytest.raises(omp.OmpError, match="no running session"):
        await agent.abort_and_prompt("x")
