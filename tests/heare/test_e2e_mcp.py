"""Protocol-level E2E test: real hub + Core + Chat + Toolbox + native_hands over 127.0.0.1."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from aiohttp.test_utils import TestServer

from heare import native_hands
from heare.api.server import Screen, build
from heare.config import Settings
from heare.core import Core
from heare.core.i18n import _
from heare.reactive.agent.chat import Chat
from heare.reactive.tools.toolbox import Toolbox
from heare.reactive.agent.language import uk


async def _until(check, seconds: float = 5.0, what: str = "") -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while not check():
        if loop.time() > end:
            raise AssertionError(f"timed out waiting for: {what}")
        await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_e2e_mcp_read_file_and_run_with_approval(monkeypatch, tmp_path: Path):
    host = "e2e"
    trusted = [f"native-hands@{host}"]
    (tmp_path / "parts.json").write_text(json.dumps(trusted), encoding="utf-8")

    sample = tmp_path / "sample.txt"
    sample.write_text("line1\nhello e2e\nline3\n", encoding="utf-8")
    marker = tmp_path / "created_by_run.txt"

    settings = Settings(
        path=tmp_path / "config.toml",
        api_token_file=tmp_path / "token",
        screens_dir=tmp_path / "screens",
        parts_file=tmp_path / "parts.json",
        parts_dir=tmp_path / "parts",
        part_tokens_file=tmp_path / "part_tokens.json",
        pair_codes_file=tmp_path / "pair_codes.json",
        memory_dir=tmp_path / "memory",
        heard_dir=tmp_path / "heard",
        backups_dir=tmp_path / "backups",
        executor_mode="normal",
    )

    async def _approval_gate(name: str, args: dict[str, Any]) -> tuple[bool, str]:
        if not name.startswith("mcp__"):
            return True, ""
        # Native reads are brain-gated only so restricted paths can ask; a
        # normal read is free. This test's gate is deliberately simple.
        if name.endswith("__read_file"):
            return True, ""
        cmd = str(args.get("command") or "").strip()
        detail = f" (`{cmd}`)" if cmd else ""
        return False, _("Allow {name}{detail}?").format(name=name, detail=detail)

    chat = Chat(
        settings,
        checkpoint_db=tmp_path / "ckpt.sqlite",
        approval_gate=_approval_gate,
    )
    core = Core(chat, memory=None, gate=None, words=uk)
    core.add_output(Screen(core))

    bodies_ref: list[Any] = [None]
    toolbox = Toolbox(
        memory=None,
        state=core.state,
        bodies=lambda: bodies_ref[0],
    )
    chat.attach_tools(toolbox)

    app = build(
        core,
        settings,
        show_bodies=lambda seen: bodies_ref.__setitem__(0, seen),
    )
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    base = f"http://127.0.0.1:{server.port}"

    hand_settings = Settings(
        path=tmp_path / "hand.toml",
        api_token_file=tmp_path / "token",
        machine_token_file=tmp_path / "no-machine-token",
        url=base,
    )
    hand_task = asyncio.create_task(
        native_hands.run(hand_settings, host=host)
    )
    core_task = asyncio.create_task(core.run())

    seen_tools: list[str] = []
    llm_turn = 0

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal llm_turn
        llm_turn += 1
        if tools:
            seen_tools[:] = [t["function"]["name"] for t in tools]
        if llm_turn == 1:
            yield {
                "type": "tool_call",
                "id": "c_read",
                "name": "mcp__native_hands__read_file",
                "arguments": json.dumps({"path": str(sample), "start_line": 2, "end_line": 2}),
            }
        elif llm_turn == 2:
            tool_msgs = [m.get("content", "") for m in messages if m.get("role") == "tool"]
            assert any("hello e2e" in c for c in tool_msgs)
            yield {"type": "delta", "text": "Read: hello e2e"}
        elif llm_turn == 3:
            yield {
                "type": "tool_call",
                "id": "c_run",
                "name": "mcp__native_hands__run",
                "arguments": json.dumps({"command": f"touch {marker}"}),
            }
        else:
            tool_msgs = [m.get("content", "") for m in messages if m.get("role") == "tool"]
            assert any("exit 0" in c for c in tool_msgs)
            yield {"type": "delta", "text": "Ran command."}

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)

    try:
        await _until(
            lambda: (
                bodies_ref[0] is not None
                and f"native-hands@{host}" in bodies_ref[0].skilled()
            ),
            what="native-hands registered its skills",
        )
        token = (tmp_path / "token").read_text(encoding="utf-8").strip()
        headers = {"X-Heare-Token": token}

        async with httpx.AsyncClient(base_url=base, headers=headers, timeout=10.0) as client:
            # 1. read_file runs without approval interrupt
            r1 = await client.post(
                "/api/input",
                json={"kind": "heard", "channel": "screen", "text": "read sample", "addressed": True},
            )
            assert r1.status_code == 200
            await _until(
                lambda: any(
                    m.get("role") == "assistant" and "Read: hello e2e" in str(m.get("content", ""))
                    for m in core.history
                ),
                what="read_file reply",
            )
            assert core.state.approval is None
            verbs = toolbox.verbs()
            assert "mcp__native_hands__read_file" in verbs
            assert "mcp__native_hands__run" in verbs

            # 2. run pauses for approval and exposes state.approval over /api/state
            r2 = await client.post(
                "/api/input",
                json={"kind": "heard", "channel": "screen", "text": "create marker", "addressed": True},
            )
            assert r2.status_code == 200
            await _until(lambda: core.state.approval is not None, what="approval state set")
            assert not marker.exists()

            st = (await client.get("/api/state")).json()
            assert st["approval"] is not None
            assert st["approval"]["tool"] == "mcp__native_hands__run"

            # 3. Approving with "yes" clears state.approval and executes command on disk
            r3 = await client.post(
                "/api/input",
                json={"kind": "heard", "channel": "screen", "text": "yes", "addressed": True},
            )
            assert r3.status_code == 200
            await _until(
                lambda: marker.exists() and core.state.approval is None,
                what="run command executed and approval cleared",
            )
            await _until(
                lambda: any(
                    m.get("role") == "assistant" and "Ran command." in str(m.get("content", ""))
                    for m in core.history
                ),
                what="final reply after approval",
            )
    finally:
        hand_task.cancel()
        core_task.cancel()
        await asyncio.gather(hand_task, core_task, return_exceptions=True)
        await server.close()
        await chat.aclose()


@pytest.mark.asyncio
async def test_cli_hands_skills_and_report_routes(tmp_path: Path):
    from heare import cli_hands, part
    from heare.api import skills

    checked = skills.checked(cli_hands._CLI_SKILLS)
    assert [s["name"] for s in checked] == [
        "code", "review", "status", "wait", "steer", "followup", "interrupt", "stop", "recent",
    ]
    assert checked[0]["effect"] == "change"

    host = "e2e-cli"
    (tmp_path / "parts.json").write_text(json.dumps([f"opencode@{host}"]), encoding="utf-8")
    settings = Settings(
        path=tmp_path / "config.toml",
        api_token_file=tmp_path / "token",
        screens_dir=tmp_path / "screens",
        parts_file=tmp_path / "parts.json",
        parts_dir=tmp_path / "parts",
        part_tokens_file=tmp_path / "part_tokens.json",
        pair_codes_file=tmp_path / "pair_codes.json",
        memory_dir=tmp_path / "memory",
        heard_dir=tmp_path / "heard",
        backups_dir=tmp_path / "backups",
    )
    from tests.heare.fakes import open_room

    room = await open_room()
    app = build(room.core, settings)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    base = f"http://127.0.0.1:{server.port}"
    try:
        token = (tmp_path / "token").read_text(encoding="utf-8").strip()
        headers = {"X-Heare-Token": token}
        async with httpx.AsyncClient(base_url=base, headers=headers, timeout=10.0) as client:
            reg = await client.post("/api/parts", json={
                "v": part.PROTOCOL, "channel": "opencode", "forms": [], "about": "cli",
                "key": f"opencode@{host}", "host": host, "skills": cli_hands._CLI_SKILLS,
            })
            assert reg.status_code == 200 and reg.json()["approved"] is True
            part_headers = {"X-Heare-Token": reg.json()["token"]}

            rep1 = await client.post("/api/skills/report", headers=part_headers, json={
                "request": "fix bug", "status": "running", "step": "reading",
            })
            assert rep1.status_code == 200
            job_id = rep1.json()["job"]
            assert room.core.state.tasks[job_id].step == "reading"

            perm = await client.post("/api/skills/permit", headers=part_headers, json={
                "job": job_id, "what": "ls", "kind": "read",
            })
            assert perm.status_code == 200 and perm.json()["allow"] is True

            rep2 = await client.post("/api/skills/report", headers=part_headers, json={
                "job": job_id, "request": "fix bug", "status": "done", "result": "All fixed.",
            })
            assert rep2.status_code == 200
            assert room.core.state.tasks[job_id].status == "done"
            assert any(
                ev.kind == "task" and ev.data.get("news") == "All fixed."
                for ev in room.core.state.journal
            )
    finally:
        await server.close()
        await room.close()
