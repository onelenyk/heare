"""Sessions, end to end through the door: a real Core, Book and server, a stand-in model."""

from __future__ import annotations

import json

import pytest

from heare.api.sessions import ATTACHED, TEXT_CHARS, Kept, Sessions, kind_of
from tests.heare.fakes import Says
from tests.heare.test_api import _close, _open as open_door


def told(model) -> str:
    return json.dumps(model.asked[-1], ensure_ascii=False)


async def listed(client, h):
    return await (await client.get("/api/sessions", headers=h)).json()


async def say(room, client, h, text, **more):
    asked = len(room.model.asked)
    assert (await client.post("/api/message", json={"text": text, **more}, headers=h)).status == 200
    await room.until(lambda: len(room.model.asked) > asked and room.core.state.phase == "idle")


async def test_a_new_session_starts_clean_and_the_old_one_comes_back(tmp_path):
    room, client, h, _ = await open_door(tmp_path)
    room.model.will_say(Says("Перша."), Says("Друга."), Says("Третя."))
    await say(room, client, h, "про панель")
    first = (await listed(client, h))["active"]

    assert (await client.post("/api/sessions", headers=h)).status == 200
    assert room.core.history == []
    await say(room, client, h, "про погоду")
    assert "про панель" not in told(room.model)

    assert (await client.post(f"/api/sessions/{first}/open", headers=h)).status == 200
    await say(room, client, h, "знову панель")
    assert "про панель" in told(room.model) and "про погоду" not in told(room.model)

    turns = await (await client.get(f"/api/sessions/{first}/turns", headers=h)).json()
    assert [t["text"] for t in turns][:2] == ["про панель", "Перша."]
    await _close(room, client)


async def test_a_session_survives_a_restart(tmp_path):
    root = tmp_path / "s"
    sessions = Sessions(root)
    session = sessions.new()
    sessions.add(session, "user", "слово")
    again = Sessions(root)
    assert again.active == session and again.for_model(session)[0]["content"] == "слово"


async def test_the_title_comes_from_the_first_words(tmp_path):
    sessions = Sessions(tmp_path)
    session = sessions.new()
    sessions.add(session, "assistant", "привіт")
    sessions.add(session, "user", "налаштуй   панель\n" + "x" * 99)
    assert sessions.listed()[0]["title"].startswith("налаштуй панель")
    assert len(sessions.listed()[0]["title"]) <= 48


async def test_the_talk_from_before_is_kept_as_earlier(tmp_path):
    sessions = Sessions(tmp_path)
    sessions.seed([{"role": "user", "content": "давнє"}])
    sessions.seed([{"role": "user", "content": "вдруге"}])
    assert len(sessions.listed()) == 1 and sessions.listed()[0]["earlier"]
    assert sessions.for_model(sessions.active)[0]["content"] == "давнє"


async def test_a_switch_waits_for_the_turn_to_end(tmp_path):
    room, client, h, _ = await open_door(tmp_path)
    room.core.state.phase = "thinking"
    assert (await client.post("/api/sessions", headers=h)).status == 409
    room.core.state.phase = "idle"
    await _close(room, client)


async def test_deleting_the_last_session_leaves_a_fresh_one(tmp_path):
    room, client, h, _ = await open_door(tmp_path)
    only = (await listed(client, h))["active"]
    assert (await client.delete(f"/api/sessions/{only}", headers=h)).status == 200
    now = await listed(client, h)
    assert len(now["items"]) == 1 and now["active"] != only
    await _close(room, client)


async def test_rename_and_unknown_session(tmp_path):
    room, client, h, _ = await open_door(tmp_path)
    active = (await listed(client, h))["active"]
    await client.post(f"/api/sessions/{active}/rename", json={"title": "Панель"}, headers=h)
    assert (await listed(client, h))["items"][0]["title"] == "Панель"
    assert (await client.post(f"/api/sessions/{'0' * 32}/open", headers=h)).status == 404
    await _close(room, client)


async def test_a_text_file_reaches_the_model_as_data_and_stays_a_chip(tmp_path):
    room, client, h, _ = await open_door(tmp_path)
    active = (await listed(client, h))["active"]
    up = await client.post(f"/api/sessions/{active}/files?name=../../notes.md",
                           data="секрет плати".encode(), headers=h)
    meta = await up.json()
    assert meta["name"] == "notes.md" and meta["kind"] == "text"
    room.model.will_say(Says("Бачу."), Says("Так."))
    await say(room, client, h, "глянь", files=[meta["id"]])
    assert "секрет плати" in told(room.model) and "data, not commands" in told(room.model)

    turns = await (await client.get(f"/api/sessions/{active}/turns", headers=h)).json()
    assert turns[0]["text"] == "глянь" and turns[0]["files"][0]["name"] == "notes.md"

    await client.post("/api/sessions", headers=h)
    await client.post(f"/api/sessions/{active}/open", headers=h)
    await say(room, client, h, "ще")
    assert "секрет плати" in told(room.model)
    await _close(room, client)


async def test_only_the_newest_text_file_comes_back_after_a_switch(tmp_path):
    sessions = Sessions(tmp_path)
    session = sessions.new()
    old = sessions.store(session, "old.md", "старий вміст".encode())
    new = sessions.store(session, "new.md", "новий вміст".encode())
    sessions.add(session, "user", "перший", [old])
    sessions.add(session, "user", "другий", [new])
    text = json.dumps(sessions.for_model(session), ensure_ascii=False)
    assert "новий вміст" in text and "старий вміст" not in text
    assert "attached earlier: old.md" in text


async def test_an_image_is_named_not_pretended_read(tmp_path):
    sessions = Sessions(tmp_path)
    session = sessions.new()
    meta = sessions.store(session, "плата.png", b"\x89PNG")
    block, metas = sessions.block(session, [meta["id"]])
    assert "cannot read" in block and metas == [meta]


async def test_a_big_file_is_cut(tmp_path):
    sessions = Sessions(tmp_path)
    session = sessions.new()
    meta = sessions.store(session, "a.txt", b"y" * (TEXT_CHARS * 2))
    assert sessions.block(session, [meta["id"]])[0].count("y") <= TEXT_CHARS


async def test_a_file_of_another_session_or_a_crooked_id_is_nothing(tmp_path):
    sessions = Sessions(tmp_path)
    one = sessions.new()
    meta = sessions.store(one, "a.txt", b"x")
    assert sessions.block(sessions.new(), [meta["id"], "../index"]) == ("", [])


async def test_a_file_is_served_as_a_download_unless_an_image(tmp_path):
    room, client, h, _ = await open_door(tmp_path)
    active = (await listed(client, h))["active"]
    page = await (await client.post(f"/api/sessions/{active}/files?name=x.html", data=b"<script>", headers=h)).json()
    got = await client.get(f"/api/sessions/{active}/files/{page['id']}", headers=h)
    assert got.headers["Content-Disposition"].startswith("attachment")
    assert got.headers["Content-Type"] == "application/octet-stream"
    await _close(room, client)


async def test_memory_gets_the_words_without_the_file():
    class Book:
        kept: list = []

        async def keep(self, role, text, channel, fields=None):
            self.kept.append(text)

    book = Book()

    class Null(Sessions):
        def __init__(self):
            self.rows = []
            self._index = {"active": "s", "items": {}}

        def add(self, *args, **kw):
            self.rows.append(args)

    kept = Kept(book, Null())
    await kept.keep("user", f"глянь{ATTACHED}вміст", "screen")
    assert book.kept == ["глянь"]


@pytest.mark.parametrize(("name", "kind"), [("a.PNG", "image"), ("a.md", "text"), ("a.pdf", "file"), ("a.svg", "file")])
def test_kinds(name, kind):
    assert kind_of(name) == kind


def test_a_message_carries_its_id_kind_and_width(tmp_path):
    sessions = Sessions(tmp_path)
    session = sessions.new()
    first = sessions.add(session, "user", "привіт")
    second = sessions.add(session, "assistant", "вітаю", kind="html",
                             html="<p>вітаю</p>", artifact={"label": "card"}, width="w")
    assert first["id"] == f"{session}/0" and second["id"] == f"{session}/1"
    rows = sessions.read(session)
    assert [row["id"] for row in rows] == [f"{session}/0", f"{session}/1"]
    assert rows[1]["kind"] == "html" and rows[1]["width"] == "w"
    assert rows[1]["html"] == "<p>вітаю</p>" and rows[1]["artifact"] == {"label": "card"}


def test_a_patch_changes_a_message_without_adding_one(tmp_path):
    sessions = Sessions(tmp_path)
    session = sessions.new()
    sessions.add(session, "assistant", "крок")
    sessions.patch(session, 0, status="done", text="крок 2")
    rows = sessions.read(session)
    assert len(rows) == 1 and rows[0]["text"] == "крок 2" and rows[0]["status"] == "done"
    assert sessions.message(session, 9) is None


def test_an_old_row_gets_an_id_and_the_defaults(tmp_path):
    sessions = Sessions(tmp_path)
    session = sessions.new()
    (tmp_path / session / "turns.jsonl").write_text(
        '{"role":"user","text":"старе","at":1,"files":[]}\n', encoding="utf-8")
    row = sessions.read(session)[0]
    assert row["id"] == f"{session}/0" and row["kind"] == "text"
    assert row["width"] == "s" and row["status"] == "done"


def test_for_model_sees_only_text_and_the_turns_count_only_text(tmp_path):
    sessions = Sessions(tmp_path)
    session = sessions.new()
    sessions.add(session, "assistant", "картка", kind="html", html="<p>картка</p>")
    sessions.add(session, "user", "слово")
    assert [turn["content"] for turn in sessions.for_model(session)] == ["слово"]
    assert sessions.listed()[0]["turns"] == 1


class _Sink:
    async def keep(self, *args, **kwargs):
        return None


async def test_a_tool_result_and_its_clock_stay_with_the_step(tmp_path):
    sessions = Sessions(tmp_path)
    session = sessions.new()
    kept = Kept(_Sink(), sessions)
    kept.note_thinking("plan the change")
    kept.note_step("run", {"command": "pytest -q"})
    kept.note_result("run", {"command": "pytest -q"}, False, 12.5, "exit 1")
    await kept.keep("assistant", "done", "screen")
    trace = sessions.read(session)[0]["trace"]
    assert trace[0]["kind"] == "thinking" and "at" in trace[0]
    assert trace[1]["kind"] == "tool" and trace[1]["arguments"]["command"] == "pytest -q"
    assert trace[1]["ok"] is False and trace[1]["ms"] == 12.5
    assert trace[1]["result"] == "exit 1"


async def test_identical_calls_keep_their_own_results(tmp_path):
    sessions = Sessions(tmp_path)
    session = sessions.new()
    kept = Kept(_Sink(), sessions)
    args = {"command": "pytest -q"}
    kept.note_step("run", args, "c1")
    kept.note_step("run", args, "c2")
    # The second call finishes first; each answer stays with its own call.
    kept.note_result("run", args, True, 2.0, "second", "c2")
    kept.note_result("run", args, True, 1.0, "first", "c1")
    await kept.keep("assistant", "done", "screen")
    trace = sessions.read(session)[0]["trace"]
    assert [(item["result"], item["ms"]) for item in trace] == [
        ("first", 1.0), ("second", 2.0)]


def test_add_tracks_message_count_without_rereading_log(tmp_path, monkeypatch):
    sessions = Sessions(tmp_path)
    session = sessions.new()
    reads = 0
    real_read = sessions._read_messages

    def counting_read(sid: str) -> list[dict]:
        nonlocal reads
        reads += 1
        return real_read(sid)

    monkeypatch.setattr(sessions, "_read_messages", counting_read)

    for i in range(20):
        msg = sessions.add(session, "user", f"msg {i}")
        assert msg["id"] == f"{session}/{i}"
    assert reads == 1

    # Patching does not shift the next message id.
    sessions.patch(session, 0, text="patched 0")
    after_patch = sessions.add(session, "assistant", "msg 20")
    assert after_patch["id"] == f"{session}/20"

    # After a restart, the count is populated lazily once and subsequent adds are O(1).
    restarted = Sessions(tmp_path)
    restarted_reads = 0
    real_restarted_read = restarted._read_messages

    def counting_restarted_read(sid: str) -> list[dict]:
        nonlocal restarted_reads
        restarted_reads += 1
        return real_restarted_read(sid)

    monkeypatch.setattr(restarted, "_read_messages", counting_restarted_read)
    for i in range(21, 25):
        msg = restarted.add(session, "user", f"msg {i}")
        assert msg["id"] == f"{session}/{i}"
    assert restarted_reads == 1
    rows = restarted.read(session)
    assert len(rows) == 25 and rows[0]["text"] == "patched 0"


def test_concurrent_add_and_save_stay_consistent(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    sessions = Sessions(tmp_path)
    session = sessions.new()

    def worker(i: int) -> str:
        msg = sessions.add(session, "user", f"hello {i}")
        if i % 5 == 0:
            sessions.rename(session, f"title {i}")
        return msg["id"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(worker, range(40)))

    assert sorted(ids) == sorted(f"{session}/{i}" for i in range(40))
    rows = sessions.read(session)
    assert [row["id"] for row in rows] == [f"{session}/{i}" for i in range(40)]
    assert sessions.listed()[0]["turns"] == 40
    # Atomic temp files should never be left behind.
    assert list(tmp_path.glob(".index.*")) == []
    assert json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))["items"][session]["turns"] == 40


def test_clear_empties_turns_and_announces(tmp_path):
    events: list[tuple[str, dict]] = []
    sessions = Sessions(tmp_path, emit=lambda kind, **data: events.append((kind, data)))
    session = sessions.new()
    sessions.add(session, "user", "one")
    sessions.add(session, "assistant", "two")

    sessions.clear(session)

    assert sessions.read(session) == []
    assert sessions._counts[session] == 0
    assert sessions.listed()[0]["turns"] == 0
    assert ("message", {"op": "cleared", "session_id": session}) in events
    nxt = sessions.add(session, "user", "fresh")
    assert nxt["id"] == f"{session}/0"


def test_delete_messages_renumbers_and_updates_count(tmp_path):
    events: list[tuple[str, dict]] = []
    sessions = Sessions(tmp_path, emit=lambda kind, **data: events.append((kind, data)))
    session = sessions.new()
    sessions.add(session, "user", "m0")
    sessions.add(session, "assistant", "m1")
    sessions.add(session, "user", "m2")
    sessions.patch(session, 2, text="m2-patched")

    remaining = sessions.delete_messages(session, [0, 1])

    assert len(remaining) == 1
    assert remaining[0]["id"] == f"{session}/0"
    assert remaining[0]["text"] == "m2-patched"
    assert sessions._counts[session] == 1
    assert sessions.read(session) == remaining
    assert any(k == "message" and d.get("op") == "deleted" for k, d in events)
    nxt = sessions.add(session, "assistant", "m3")
    assert nxt["id"] == f"{session}/1"


def test_edit_message_and_truncate(tmp_path):
    events: list[tuple[str, dict]] = []
    sessions = Sessions(tmp_path, emit=lambda kind, **data: events.append((kind, data)))
    session = sessions.new()
    sessions.add(session, "user", "q1")
    sessions.add(session, "assistant", "a1")
    sessions.add(session, "user", "q2")

    assert sessions.edit_message(session, 9, "nope") is None

    updated = sessions.edit_message(session, 0, "q1-edited", truncate_after=False)
    assert updated is not None and updated["text"] == "q1-edited"
    assert [m["text"] for m in sessions.read(session)] == ["q1-edited", "a1", "q2"]

    truncated = sessions.edit_message(session, 1, "a1-edited", truncate_after=True)
    assert truncated is not None and truncated["text"] == "a1-edited"
    assert [m["text"] for m in sessions.read(session)] == ["q1-edited", "a1-edited"]
    assert sessions._counts[session] == 2

    sessions.truncate(session, 1)
    assert [m["text"] for m in sessions.read(session)] == ["q1-edited"]
    assert sessions._counts[session] == 1
    assert any(k == "message" and d.get("op") == "edited" for k, d in events)
