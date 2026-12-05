"""E2E for the hands' sign-in: a real hub and a real cli-hands part over
127.0.0.1, driving omp's login dialog through a fake omp process — the
person picks a provider, pastes the key, and the card says signed in."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest
from aiohttp.test_utils import TestServer

from heare import cli_hands
from heare.api.server import build
from heare.config import Settings
from heare.core import Core
from heare.reactive.agent.chat import Chat
from heare.reactive.agent.language import uk


def _shim(folder: Path) -> Path:
    """An executable named ``omp`` that runs the fake omp process."""
    folder.mkdir(parents=True, exist_ok=True)
    fake = Path(__file__).with_name("fake_omp.py")
    path = folder / "omp"
    path.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n',
        encoding="utf-8")
    path.chmod(0o700)
    return path


@pytest.mark.asyncio
async def test_e2e_login_from_the_card(monkeypatch, tmp_path: Path):
    host = "e2e"
    trusted = [f"omp@{host}"]
    (tmp_path / "parts.json").write_text(json.dumps(trusted), encoding="utf-8")

    shim = _shim(tmp_path / "bin")
    opened: list[str] = []
    monkeypatch.setattr(cli_hands.webbrowser, "open",
                        lambda url, *a, **k: opened.append(url))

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
        executor_binary=str(shim),
        executor_mode="normal",
    )

    chat = Chat(settings, checkpoint_db=tmp_path / "ckpt.sqlite")
    core = Core(chat, memory=None, gate=None, words=uk, fit=None, auto_recall=False)

    app = build(core, settings)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    base = f"http://127.0.0.1:{server.port}"

    hand_settings = Settings(
        path=tmp_path / "hand.toml",
        api_token_file=tmp_path / "token",
        machine_token_file=tmp_path / "no-machine-token",
        url=base,
        executor_binary=str(shim),
    )
    hand_task = asyncio.create_task(cli_hands.run(hand_settings, host=host))

    async def bodies() -> dict:
        r = await client.get("/api/state")
        return (r.json() or {}).get("bodies") or {}

    async def note() -> str:
        body = (await bodies()).get(f"omp@{host}") or {}
        return str((body.get("values") or {}).get("login_note") or "")

    async def wait_until(check, what: str, seconds: float = 5.0) -> None:
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while True:
            result = check()
            if asyncio.iscoroutine(result):
                result = await result
            if result:
                return
            if loop.time() > end:
                raise AssertionError(f"timed out waiting for: {what}")
            await asyncio.sleep(0.02)

    async def wait_note(predicate, what: str) -> None:
        loop = asyncio.get_running_loop()
        end = loop.time() + 5.0
        while True:
            n = await note()
            if predicate(n):
                return
            if loop.time() > end:
                raise AssertionError(f"timed out waiting for: {what} (last note {n!r})")
            await asyncio.sleep(0.02)

    try:
        token = (tmp_path / "token").read_text(encoding="utf-8").strip()
        headers = {"X-Heare-Token": token}
        async with httpx.AsyncClient(base_url=base, headers=headers,
                                     timeout=10.0) as client:
            # The part knocks and is approved from the trusted list.
            async def approved() -> bool:
                return any(b.get("state") == "approved"
                           for b in (await bodies()).values())
            await wait_until(approved, "omp hands approved")

            # The provider list came from omp; pick deepseek, then sign in.
            controls = {
                c.get("name"): c
                for c in ((await bodies()).get(f"omp@{host}") or {}).get("ui") or []
            }
            assert "login_provider" in controls, "the card offers a provider"
            assert "login" in controls and controls["login"]["kind"] == "button"

            r = await client.post("/api/controls", json={
                "part": f"omp@{host}", "name": "login_provider", "value": "deepseek"})
            assert r.status_code == 200

            r = await client.post("/api/controls", json={
                "part": f"omp@{host}", "name": "login", "value": True})
            assert r.status_code == 200

            # omp asked for a key; the card waits for it in the secret field.
            await wait_note(
                lambda n: "Paste" in n or "key" in n.lower(),
                "omp asked for the key")
            # The browser page was opened for the person to fetch the key.
            assert any("example.test/keys" in u for u in opened)

            # A wrong key is refused: the note carries omp's own error.
            r = await client.post("/api/controls", json={
                "part": f"omp@{host}", "name": "login_key", "value": "sk-bad"})
            assert r.status_code == 200
            await wait_note(
                lambda n: "validation failed" in n.lower(),
                "wrong key refused")

            # A good key signs in; the note flips.
            r = await client.post("/api/controls", json={
                "part": f"omp@{host}", "name": "login_provider", "value": "deepseek"})
            assert r.status_code == 200
            r = await client.post("/api/controls", json={
                "part": f"omp@{host}", "name": "login", "value": True})
            assert r.status_code == 200
            await wait_note(
                lambda n: "Paste" in n or "key" in n.lower(),
                "omp asked again")
            r = await client.post("/api/controls", json={
                "part": f"omp@{host}", "name": "login_key", "value": "sk-good"})
            assert r.status_code == 200
            await wait_note(
                lambda n: "signed in" in n.lower() or "увійшов" in n.lower(),
                "signed in")
            # The key never echoes back into the card's values.
            body = (await bodies()).get(f"omp@{host}") or {}
            assert (body.get("values") or {}).get("login_key", "") == ""
    finally:
        hand_task.cancel()
        await asyncio.gather(hand_task, return_exceptions=True)
        await server.close()
        await chat.aclose()
