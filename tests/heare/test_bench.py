"""The bench: a real brain, real native hands and virtual boards, over real HTTP.

No network beyond 127.0.0.1 and no live models: the brain is built on a
temporary home, and parts expose their skills directly via Toolbox MCP tools.
"""

from __future__ import annotations

import asyncio
import contextlib
import json

from aiohttp.test_utils import TestServer

from heare import native_hands, sim
from heare.api.server import Screen, build
from heare.config import Settings
from heare.core.forms import Task
from heare.reactive.agent.language import uk
from heare.reactive.tools.toolbox import Toolbox
from tests.heare.fakes import open_room

HOST = "bench"


class Bench:
    def __init__(self, room, settings, boards, toolbox: Toolbox):
        self.room, self.settings = room, settings
        self.boards, self.toolbox = boards, toolbox

    async def until(self, check, seconds: float = 5.0, what: str = "") -> None:
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while not check():
            if loop.time() > end:
                raise AssertionError(f"the bench waited in vain: {what}")
            await asyncio.sleep(0.02)


@contextlib.asynccontextmanager
async def bench(tmp_path, *boards: sim.Board, hands: tuple[str, ...] = (HOST,)):
    trusted = [f"native-hands@{host}" for host in hands] + [b.pid for b in boards]
    (tmp_path / "parts.json").write_text(json.dumps(trusted), encoding="utf-8")
    room = await open_room()
    room.core.add_output(Screen(room.core))
    brain = Settings(
        path=tmp_path / "config.toml", api_token_file=tmp_path / "token",
        screens_dir=tmp_path / "screens", parts_file=tmp_path / "parts.json",
        parts_dir=tmp_path / "parts", part_tokens_file=tmp_path / "part_tokens.json",
        pair_codes_file=tmp_path / "pair_codes.json", memory_dir=tmp_path / "memory",
        heard_dir=tmp_path / "heard", backups_dir=tmp_path / "home" / "backups",
    )
    bodies_ref: list = [None]
    app = build(room.core, brain, show_bodies=lambda seen: bodies_ref.__setitem__(0, seen))
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()

    def settings_for(name: str) -> Settings:
        return Settings(path=tmp_path / f"part-{name}.toml",
                        api_token_file=tmp_path / "token",
                        machine_token_file=tmp_path / "no-machine-token",
                        url=f"http://127.0.0.1:{server.port}")

    tasks = [asyncio.create_task(sim.live(b, settings_for(b.name))) for b in boards]
    tasks += [asyncio.create_task(native_hands.run(settings_for(f"hand-{host}"), host))
              for host in hands]
    toolbox = Toolbox(
        memory=None, state=room.core.state,
        delegate=lambda r, c=False, h="": Task(1, r, ""),
        stop=lambda: 0, words=uk, has_executors=lambda: False,
        bodies=lambda: bodies_ref[0],
    )
    found = Bench(room, settings_for(f"hand-{hands[0]}"), {b.pid: b for b in boards}, toolbox)
    try:
        await found.until(
            lambda: (
                bodies_ref[0] is not None
                and all(f"native-hands@{h}" in bodies_ref[0].skilled() for h in hands)
                and all(b.let_in.is_set() for b in boards)
            ),
            what="native-hands and boards registered",
        )
        await asyncio.sleep(0.05)
        yield found
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await server.close()
        await room.close()


async def test_board_skill_runs_directly_over_mcp(tmp_path):
    desk = sim.Board("desk")
    async with bench(tmp_path, desk) as b:
        verbs = b.toolbox.verbs()
        show_name = next(k for k in verbs if k.startswith("mcp__desk") and k.endswith("__show"))
        _schema, run_show = verbs[show_name]
        ans = await run_show({"text": "hello", "seconds": 5})
        assert ans == "shown: hello"
        assert desk.shown == "hello"


async def test_native_hands_skills_run_over_http(tmp_path):
    sample = tmp_path / "note.txt"
    sample.write_text("bench line 1\nbench line 2\n", encoding="utf-8")
    async with bench(tmp_path) as b:
        verbs = b.toolbox.verbs()
        read_name = next(k for k in verbs if k.startswith("mcp__native_hands") and k.endswith("__read_file"))
        run_name = next(k for k in verbs if k.startswith("mcp__native_hands") and k.endswith("__run"))
        assert b.toolbox.requires_approval(read_name) is False
        assert b.toolbox.requires_approval(run_name) is True

        _s1, run_read = verbs[read_name]
        got = await run_read({"path": str(sample), "start_line": 2, "end_line": 2})
        assert "bench line 2" in got

        _s2, run_cmd = verbs[run_name]
        cmd_out = await run_cmd({"command": "echo bench_ok", "cwd": str(tmp_path)})
        assert "bench_ok" in cmd_out
