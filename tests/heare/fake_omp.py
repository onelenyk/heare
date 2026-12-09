"""An omp process that does nothing: for testing the executor.

What it does is chosen by a word in the task — WRITE asks before it changes
something, READ asks to look, ASK asks the person a question, HANG works
until it is aborted, DIE exits, and REPORT writes the child's environment
and cwd to a path and answers.

It speaks omp's RPC: one JSON frame per line over stdio. ``ready`` first,
a ``response`` per command, ``prompt_result`` after a prompt, approval as
``extension_ui_request`` (select), a question as ``extension_ui_request``
(ask), and the reads the hands make after the work (``get_state``,
``get_session_stats``, ``get_last_assistant_text``).
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time

_SEQ = [0]


def _seq() -> int:
    _SEQ[0] += 1
    return _SEQ[0]


class World:
    def __init__(self) -> None:
        self.session_id = f"s-fake-{os.getpid()}"
        self.todo: list[dict] = [{"content": "щось", "status": "completed"}]
        self.last_text = ""
        self.modes: dict[str, str] = {}
        self.steers: list[str] = []
        self.followups: list[str] = []
        self.interrupts: list[str] = []


WORLD = World()


def _send(frame: dict) -> None:
    sys.stdout.write(json.dumps(frame) + "\n")
    sys.stdout.flush()


def _reply(command_id: str, command: str, data: dict | None = None) -> None:
    frame: dict = {"id": command_id, "type": "response", "command": command,
                   "success": True}
    if data is not None:
        frame["data"] = data
    _send(frame)


def _result(pid: str, status: str = "completed", settled: bool | None = None) -> None:
    _send({"type": "prompt_result", "id": pid, "status": status,
           "agentInvoked": True,
           "sessionSettled": (status == "completed") if settled is None else settled})


def _delta(text: str) -> None:
    WORLD.last_text = text
    _send({"type": "message_update", "messageId": "m",
           "assistantMessageEvent": {"type": "text_delta", "delta": text}})


def _await_request(rid: str) -> dict:
    """Read stdin until the matching extension_ui_response comes back."""
    for line in sys.stdin:
        try:
            frame = json.loads(line)
        except ValueError:
            continue
        if frame.get("type") == "extension_ui_response" and frame.get("id") == rid:
            return frame
    return {}


def _approve() -> bool:
    """Ask before a change, and read the answer; True when allowed."""
    _send({"type": "extension_ui_request", "id": "ui_write",
           "method": "select",
           "title": "Allow tool: write\nPath: note.txt\nContent:\nhi",
           "options": ["Approve", "Approve write for this session", "Deny"]})
    return _await_request("ui_write").get("value") == "Approve"


def _ask() -> str:
    _send({"type": "extension_ui_request", "id": "ui_ask", "method": "ask",
           "questions": [{"question": "Куди писати?"}]})
    answers = _await_request("ui_ask").get("answers") or [""]
    return str(answers[0])


def _stepped(name: str, text: str) -> None:
    """One command the fake received, as an event the client can see."""
    _send({"type": "tool_execution_start", "toolCallId": f"{name}-{_seq()}",
           "toolName": name, "args": {"command": text}})


def _control(pid: str, want: str = "") -> None:
    """Stay inside a turn and answer what arrives while it runs.

    ``want`` names the command that ends the turn when it arrives; with no
    ``want`` the turn runs until aborted, as a long command would.
    """
    while True:
        line = sys.stdin.readline()
        if not line:
            _result(pid, "aborted")
            return
        try:
            frame = json.loads(line)
        except ValueError:
            continue
        kind = str(frame.get("type") or "")
        rid = str(frame.get("id") or "")
        text = str(frame.get("message") or "")
        if kind == "abort":
            _reply(rid, "abort")
            _result(pid, "aborted")
            return
        if kind == "steer":
            WORLD.steers.append(text)
            _reply(rid, "steer", {"accepted": True})
            _stepped("steer", text)
            if want == "steer":
                _result(pid)
                return
        elif kind == "follow_up":
            WORLD.followups.append(text)
            _reply(rid, "follow_up", {"queued": True})
            _stepped("followup", text)
            if want == "followup":
                _result(pid)
                return
        elif kind == "abort_and_prompt":
            WORLD.interrupts.append(text)
            _reply(rid, "abort_and_prompt")
            _stepped("interrupt", text)
            _result(pid, "aborted")
            return
        else:
            _reply(rid, kind)


def _run_turn(pid: str, text: str) -> None:
    """One prompt: the events it makes, then the prompt_result."""
    if "DIE" in text:
        sys.exit(3)  # the process dies: the stream ends, no prompt_result
    if "ERROR" in text:
        _send({"type": "prompt_result", "id": pid, "status": "error",
               "agentInvoked": True, "sessionSettled": True,
               "error": {"message": "No API key found for openrouter.",
                         "retryable": False}})
        return
    if "WRITE" in text:
        if not _approve():
            _result(pid)
            return
        _delta("Записано.")
    elif "READ" in text:
        _delta("Записано.")
    elif "ASK" in text:
        _delta(f"Записано у {_ask()}.")
    elif "HANG" in text:
        # A command that runs: a step is told, then work until aborted.
        _send({"type": "tool_execution_start", "toolCallId": "hang",
               "toolName": "bash", "args": {"command": "sleep 999"}})
        _control(pid)
        return
    elif "STEER" in text:
        _control(pid, want="steer")
        return
    elif "FOLLOWUP" in text:
        _control(pid, want="followup")
        return
    elif "SETTLE" in text:
        _delta("Зроблено.")
        _result(pid, settled=False)
        time.sleep(1.0)
        _send({"type": "session_settled"})
        return
    elif "SLOW" in text:
        rest = text.split("SLOW", 1)[1].strip().split()
        delay = 0.05
        with contextlib.suppress(ValueError):
            delay = float(rest[0]) if rest else delay
        time.sleep(max(0.0, delay))
        _delta("Зроблено.")
    elif "REPORT" in text:
        path = text.split("REPORT", 1)[1].strip().split()[0]
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"env": dict(os.environ), "cwd": os.getcwd()}, fh)
        except OSError:
            pass
        _delta("Записано.")
    else:
        _delta("Зроблено.")
    _result(pid)


def main() -> None:
    _send({"type": "ready", "protocolVersion": 1,
           "supportedProtocolVersions": [1, 2], "maxFrameBytes": 1048576,
           "maxReassembledFrameBytes": 67108864})
    for line in sys.stdin:
        try:
            frame = json.loads(line)
        except ValueError:
            continue
        kind = frame.get("type") or ""
        pid = str(frame.get("id") or "")
        if kind == "prompt":
            _reply(pid, "prompt", {"agentInvoked": True})
            _run_turn(pid, str(frame.get("message") or ""))
        elif kind == "abort":
            _reply(pid, "abort")
        elif kind in ("set_steering_mode", "set_follow_up_mode", "set_interrupt_mode"):
            WORLD.modes[kind] = str(frame.get("mode") or "")
            _reply(pid, kind, {"mode": WORLD.modes[kind]})
        elif kind == "steer":
            WORLD.steers.append(str(frame.get("message") or ""))
            _reply(pid, "steer", {"accepted": True})
        elif kind == "follow_up":
            WORLD.followups.append(str(frame.get("message") or ""))
            _reply(pid, "follow_up", {"queued": True})
        elif kind == "abort_and_prompt":
            WORLD.interrupts.append(str(frame.get("message") or ""))
            _reply(pid, "abort_and_prompt")
        elif kind == "get_state":
            _reply(pid, "get_state", {
                "sessionId": WORLD.session_id,
                "sessionFile": f"/tmp/fake-{WORLD.session_id}.jsonl",
                "todoPhases": [{"name": "p", "tasks": WORLD.todo}],
            })
        elif kind == "get_session_stats":
            _reply(pid, "get_session_stats", {
                "sessionId": WORLD.session_id,
                "tokens": {"input": 10, "output": 5, "reasoning": 0},
                "cost": 0.0001,
            })
        elif kind == "login":
            _send({"type": "extension_ui_request", "id": "ui_url", "method": "open_url",
                   "url": "https://example.test/keys",
                   "instructions": "Create your key at this page"})
            _send({"type": "extension_ui_request", "id": "ui_key", "method": "input",
                   "title": "Paste your key", "placeholder": "sk-..."})
            key = _await_request("ui_key").get("value") or ""
            if key == "sk-good":
                _reply(pid, "login")
            else:
                _send({"type": "response", "id": pid, "command": "login",
                       "success": False, "error": "API key validation failed"})
        elif kind == "get_login_providers":
            _reply(pid, "get_login_providers", {"providers": [
                {"id": "deepseek", "name": "DeepSeek", "authenticated": True},
                {"id": "openrouter", "name": "OpenRouter", "authenticated": False},
            ]})
        elif kind == "get_last_assistant_text":
            _reply(pid, "get_last_assistant_text", {"text": WORLD.last_text})
        elif kind == "set_host_tools":
            _reply(pid, "set_host_tools", {"toolNames": ["heare_show"]})
        elif kind == "switch_session":
            _reply(pid, "switch_session")
        elif kind == "new_session":
            WORLD.session_id = f"s-fake-{os.getpid()}-{_seq()}"
            _reply(pid, "new_session")
        elif kind == "fork":
            WORLD.session_id = "s-fake-2"
            _reply(pid, "fork", {"sessionId": WORLD.session_id})
        else:
            _reply(pid, kind)


if __name__ == "__main__":
    main()
