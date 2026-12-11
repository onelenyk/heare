"""The wire every body uses: how a part knocks."""

from __future__ import annotations

import asyncio
import json
import logging
from importlib import metadata

import httpx

from heare import part
from heare.core import PROTOCOL


def _brain(answers: list):
    """A brain that answers each knock with the next of *answers*."""
    async def handler(request: httpx.Request) -> httpx.Response:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, float):
            await asyncio.sleep(answer)
            return httpx.Response(200, json={"approved": True})
        return httpx.Response(200, json=answer)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_a_brain_not_up_yet_is_waited_for(monkeypatch, capsys):
    monkeypatch.setattr(part, "RETRY_S", 0.0)
    down = httpx.ConnectError("refused")
    async with _brain([down, down, {"approved": True}]) as client:
        answer = await part.knock(client, "http://brain", {"channel": "eyes"})
    assert answer == {"approved": True}
    err = capsys.readouterr().err
    assert err.count("мозок ще не відповідає") == 1


async def test_a_trusted_part_knocks_in_silence(capsys):
    async with _brain([{"approved": True}]) as client:
        await part.knock(client, "http://brain", {"channel": "eyes"})
    assert capsys.readouterr().err == ""


async def test_a_slow_answer_says_it_waits_for_the_person(monkeypatch, capsys):
    monkeypatch.setattr(part, "ASKING_S", 0.01)
    async with _brain([0.05]) as client:
        await part.knock(client, "http://brain", {"channel": "eyes"})
    assert "чекаю, доки мене одобрять" in capsys.readouterr().err


def test_a_sync_client_knocks_too():
    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"approved": True})))
    assert asyncio.run(part.knock(client, "http://brain", {})) == {"approved": True}


def _settings(tmp_path):
    from heare.config import Settings
    token = tmp_path / "token"
    token.write_text("master", encoding="utf-8")
    return Settings(path=tmp_path / "config.toml", api_token_file=token,
                    machine_token_file=tmp_path / "machine")


async def test_a_part_is_let_in_with_its_own_key_and_does_its_work(tmp_path):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={
            "approved": True, "pid": "eyes@mac", "token": "own"})

    async def work(wire: part.Wire) -> int:
        assert wire.pid == "eyes@mac" and wire.channel == "eyes"
        await wire.post("/api/input", {"kind": "note"})
        return 7

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    code = await part.live({"channel": "eyes", "key": "eyes@mac"}, work,
                           settings=_settings(tmp_path), client=client)
    await client.aclose()

    assert code == 7
    knock, note = seen
    assert knock.headers["X-Heare-Token"] == "master"
    assert json.loads(knock.content)["v"] == part.PROTOCOL
    assert note.headers["X-Heare-Token"] == "own"


async def test_a_refused_part_does_no_work(tmp_path, capsys):
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"approved": False, "why": "ні"})))

    async def work(wire):
        raise AssertionError("a refused part must not work")

    assert await part.live({"channel": "eyes"}, work,
                           settings=_settings(tmp_path), client=client) == part.EXIT_REJECTED
    assert "мозок не одобрив: ні" in capsys.readouterr().err
    await client.aclose()


async def test_a_part_that_knocks_and_is_rejected_returns_the_rejected_code(tmp_path):
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"approved": False, "why": "no"})))

    async def work(wire):
        raise AssertionError("a rejected part must not work")

    code = await part.live({"channel": "eyes"}, work,
                           settings=_settings(tmp_path), client=client)
    await client.aclose()

    assert code == part.EXIT_REJECTED


async def _refused_stream(tmp_path, monkeypatch, status: int) -> int:
    """A part let in, whose next stream the brain refuses with *status*."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/events":
            return httpx.Response(status, text="no token")
        return httpx.Response(200, json={"approved": True, "pid": "eyes@mac"})

    class Refusing(httpx.AsyncClient):
        """The client the part makes for its stream, on a mock brain."""

        def __init__(self, **kw):
            kw.setdefault("transport", httpx.MockTransport(handler))
            super().__init__(**kw)

    monkeypatch.setattr(part.httpx, "AsyncClient", Refusing)

    async def work(wire):
        await asyncio.sleep(30)  # a part that would run forever
        return 0

    client = Refusing()
    try:
        return await asyncio.wait_for(
            part.live({"channel": "eyes"}, work, settings=_settings(tmp_path),
                      client=client), 2.0)
    finally:
        await client.aclose()


async def test_a_part_whose_key_was_revoked_stops_instead_of_knocking_forever(tmp_path, monkeypatch):
    """The brain no longer knows this part: no retry brings its key back,
    and a body that knocks at a door that will not open every second is a
    busy loop, not a beacon. It leaves with the code the keeper parks it on."""
    assert await _refused_stream(tmp_path, monkeypatch, 401) == part.EXIT_REFUSED
    assert await _refused_stream(tmp_path, monkeypatch, 403) == part.EXIT_REFUSED


async def test_a_stream_with_no_route_ends_the_part_with_that_code(tmp_path, monkeypatch):
    assert await _refused_stream(tmp_path, monkeypatch, 404) == part.EXIT_NO_ROUTE


async def test_a_call_outlives_a_brain_that_restarts(monkeypatch):
    monkeypatch.setattr(part, "RETRY_S", 0.0)
    answers = [httpx.RemoteProtocolError("dropped"), httpx.ConnectError("down"),
               httpx.Response(200, json={"id": 3})]

    def handler(request):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        wire = part.Wire(client, "http://brain", "opencode", "opencode@mac", "k")
        assert (await wire.post("/api/executor/claim")).json() == {"id": 3}


async def test_a_part_reports_a_process_event_without_conversation_words():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        wire = part.Wire(client, "http://brain", "eyes", "eyes@mac", "k")
        wire.log("stream", "the stream broke", "warning")
        await wire.settle()

    assert seen == [{
        "v": PROTOCOL, "channel": "eyes", "kind": "log",
        "log": {"kind": "stream", "level": "warning",
                "message": "the stream broke"},
    }]


async def test_the_stream_is_read_with_the_key_and_only_this_channel_passes(monkeypatch):
    seen: list[httpx.Request] = []
    got: list[dict] = []
    real = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = "".join(f"data: {json.dumps(e)}\n\n" for e in (
            {"kind": "said", "channel": "voice"},
            {"kind": "said", "channel": "screen"}))
        return httpx.Response(200, text=body,
                              headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(part.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    following = asyncio.create_task(part.follow("http://brain", "secret", "voice", got.append))
    while not got:
        await asyncio.sleep(0.01)
    following.cancel()
    await asyncio.gather(following, return_exceptions=True)

    assert seen[0].url.params["token"] == "secret"
    assert got == [{"kind": "said", "channel": "voice"}]


async def test_a_part_knocks_with_its_version_and_may_name_its_own(tmp_path):
    knocks: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        knocks.append(json.loads(request.content))
        return httpx.Response(200, json={"approved": True, "pid": "eyes@mac"})

    async def work(wire: part.Wire) -> int:
        return 0

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    settings = _settings(tmp_path)
    await part.live({"channel": "eyes"}, work, settings=settings, client=client)
    await part.live({"channel": "eyes", "version": "9.9.9"}, work,
                    settings=settings, client=client)
    await client.aclose()

    assert knocks[0]["version"] == metadata.version("heare")
    assert knocks[1]["version"] == "9.9.9"


async def test_a_part_says_when_it_began_and_its_errors_reach_its_card(tmp_path):
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"approved": True, "pid": "eyes@mac"})

    async def work(wire: part.Wire) -> int:
        logging.getLogger("heare.eyes").error("the camera is gone")
        await asyncio.sleep(0.01)
        await wire.settle()
        return 0

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await part.live({"channel": "eyes"}, work, settings=_settings(tmp_path),
                    client=client)
    await client.aclose()

    knock = seen[0]
    reported = next(body for body in seen if body.get("kind") == "state")
    logged = next(body for body in seen if body.get("kind") == "log")
    assert knock["started"] == part.STARTED
    assert reported["values"]["trouble"].endswith(" the camera is gone")
    assert logged["log"] == {
        "kind": "trouble", "level": "error", "message": "the camera is gone"}
    # Gone with the part: a later error in this process is no one's card.
    assert not any(isinstance(h, part._Trouble) for h in logging.getLogger().handlers)


async def test_a_stream_gone_silent_is_opened_again(monkeypatch):
    """The brain beats every 5 s; a stream that says nothing for longer is
    dead, even when no socket says so, and the part knocks again."""
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    async def mute(request):
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await asyncio.sleep(30)
        return response

    app = web.Application()
    app.router.add_get("/api/events", mute)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setattr(part, "SILENT_S", 0.3)
    monkeypatch.setattr(part, "RETRY_S", 0.05)
    opened: list[int] = []
    following = asyncio.create_task(part.follow(
        str(server.make_url("")).rstrip("/"), "secret", "voice", lambda e: None,
        on_open=lambda: opened.append(1)))
    try:
        for _ in range(100):
            if len(opened) >= 2:
                break
            await asyncio.sleep(0.05)
    finally:
        following.cancel()
        await asyncio.gather(following, return_exceptions=True)
        await server.close()
    assert len(opened) >= 2


async def test_a_part_without_a_token_waits_instead_of_crashing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(part, "TOKEN_WAIT_S", 0.01)
    monkeypatch.setattr(part, "TOKEN_WAIT_MAX_S", 0.02)
    settings = _settings(tmp_path)
    (tmp_path / "token").unlink()

    async def work(wire):
        raise AssertionError("a part with no key must not work")

    waiting = asyncio.create_task(part.live({"channel": "eyes"}, work, settings=settings))
    try:
        await asyncio.sleep(0.15)
        assert not waiting.done()
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)

    err = capsys.readouterr().err
    assert str(tmp_path / "token") in err
    assert "Traceback" not in err
    assert err.count(str(tmp_path / "token")) <= 9


def test_a_broken_stream_always_says_why_and_never_its_token():
    import httpx
    from heare.part import broke
    said = broke(httpx.ReadTimeout(""), opened=100.0, last=130.0, events=7, now=145.0)
    assert said == "ReadTimeout (after 45 s, silent 15 s, 7 events)"
    said = broke(httpx.ConnectError("no route to http://b/api/events?token=SECRET123"), None, None, 0)
    assert said.startswith("ConnectError: ") and "SECRET123" not in said and "(before it opened)" in said
