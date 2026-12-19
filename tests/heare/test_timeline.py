"""The timeline: messages over a session, and HTML sanitization for cards."""

from __future__ import annotations

from heare.api.sessions import Sessions
from heare.api.timeline import Timeline, clean


def test_clean_strips_unsafe_markup_from_inline_cards():
    dirty = ('<style>#pult{display:none}</style>'
             '<p onclick="steal()">привіт</p><a href="javascript:steal()">x</a>'
             '<iframe src="//evil"></iframe><link rel="stylesheet" href="//evil.css">'
             '<form action="https://evil.example"><input name="x">'
             '<img src="https://evil.example/beacon"></form>')
    cleaned = clean(dirty)
    for bad in ("<style", "onclick", "javascript:", "iframe", "<link", "<form", "<input", "<img", "https://evil"):
        assert bad not in cleaned
    assert "привіт" in cleaned


def test_clean_keeps_script_styles_and_handlers_for_sealed_live_cards():
    live = ('<style>@keyframes a{to{opacity:0}} '
            '#x{background:url("https://evil.example/x.png")}</style>'
            '<img src="https://evil.example/x.png">'
            '<iframe src="//evil"></iframe><a href="javascript:steal()">x</a>'
            '<button onclick="go()">x</button><script>go()</script>')
    cleaned = clean(live)
    assert "<style>" in cleaned and "@keyframes" in cleaned
    assert 'onclick="go()"' in cleaned and "<img" in cleaned and "go()" in cleaned
    assert "iframe" not in cleaned and "javascript:" not in cleaned


def test_show_puts_a_card_and_the_context_names_it(tmp_path):
    import asyncio

    sessions = Sessions(tmp_path / "s")
    session = sessions.new()
    timeline = Timeline(sessions)
    said = asyncio.run(timeline.show({
        "html": "<table><tr><td>a</td></tr></table>", "say": "Ось таблиця."}))
    rows = sessions.read(session)
    assert said == "Ось таблиця."
    assert rows[0]["kind"] == "html" and rows[0]["width"] == "w"
    assert rows[0]["artifact"]["label"] == "table"
    assert rows[0]["id"] in timeline.context()


def test_show_keeps_the_script_so_the_page_can_run_the_app(tmp_path):
    import asyncio

    sessions = Sessions(tmp_path / "s")
    session = sessions.new()
    timeline = Timeline(sessions)
    said = asyncio.run(timeline.show({
        "html": '<h3>Mini app</h3><style>#x{animation:pulse 1s infinite}</style>'
                '<script>document.getElementById("x").textContent = "ran"</script>',
        "say": "Ось застосунок."}))
    row = sessions.read(session)[0]
    assert said == "Ось застосунок."
    assert "<script>" in row["html"] and "<style>" in row["html"]
    assert row["artifact"]["live"] is True


async def test_toolbox_exposes_unified_show(tmp_path):
    from heare.core.state import State
    from heare.reactive.tools.toolbox import Toolbox
    from tests.heare.plugin_support import boot_plugin_features

    sessions = Sessions(tmp_path / "s")
    sessions.new()
    timeline = Timeline(sessions)
    toolbox = Toolbox()
    await boot_plugin_features(toolbox, tmp_path, ("show",), {"show": timeline})
    verbs = toolbox.verbs()
    assert "show" in verbs
    schema, _fn = verbs["show"]
    assert schema["function"]["name"] == "show"
    assert "show" in toolbox.acknowledging()
    props = schema["function"]["parameters"]["properties"]
    for key in ("say", "html", "code", "lang", "file", "url", "embed", "kind", "title", "width", "label"):
        assert key in props



def test_show_code_diff_and_python(tmp_path):
    import asyncio

    sessions = Sessions(tmp_path / "s")
    session = sessions.new()
    timeline = Timeline(sessions)

    said_diff = asyncio.run(timeline.show({
        "code": "--- a/app.py\n+++ b/app.py\n-old\n+new\n",
        "lang": "diff",
        "title": "app.py diff",
        "say": "Ось див.",
    }))
    said_py = asyncio.run(timeline.show({
        "code": "def hello():\n    return 'hi'\n",
        "lang": "python",
        "say": "Ось код.",
    }))
    rows = sessions.read(session)
    assert said_diff == "Ось див."
    assert said_py == "Ось код."
    assert rows[0]["kind"] == "code" and rows[0]["width"] == "w"
    assert rows[0]["artifact"] == {
        "label": "diff", "title": "app.py diff", "lang": "diff",
        "code": "--- a/app.py\n+++ b/app.py\n-old\n+new\n",
    }
    assert rows[1]["kind"] == "code" and rows[1]["width"] == "w"
    assert rows[1]["artifact"] == {
        "label": "python", "title": "python", "lang": "python",
        "code": "def hello():\n    return 'hi'\n",
    }
    ctx = timeline.context()
    assert rows[0]["id"] in ctx and "[diff]" in ctx
    assert rows[1]["id"] in ctx and "[python]" in ctx


def test_show_url_link_and_embed_web(tmp_path):
    import asyncio

    sessions = Sessions(tmp_path / "s")
    session = sessions.new()
    timeline = Timeline(sessions)

    err = asyncio.run(timeline.show({"url": "javascript:x", "say": "x"}))
    assert err
    assert sessions.read(session) == []

    said_link = asyncio.run(timeline.show({"url": "https://example.com/a", "say": "Лінк."}))
    said_web = asyncio.run(timeline.show({
        "url": "https://example.com/app", "embed": True, "title": "Example", "say": "Веб.",
    }))
    rows = sessions.read(session)
    assert said_link == "Лінк."
    assert rows[0]["kind"] == "link" and rows[0]["width"] == "s"
    assert rows[0]["artifact"] == {
        "url": "https://example.com/a", "title": "https://example.com/a", "host": "example.com",
    }
    assert said_web == "Веб."
    assert rows[1]["kind"] == "web" and rows[1]["width"] == "w"
    assert rows[1]["artifact"] == {
        "url": "https://example.com/app", "title": "Example", "host": "example.com", "label": "web",
    }
    ctx = timeline.context()
    assert "[link]" in ctx and "[web]" in ctx


def test_show_file_session_id_and_local_files(tmp_path):
    import asyncio

    sessions = Sessions(tmp_path / "s")
    session = sessions.new()
    timeline = Timeline(sessions)

    # 1. Session file_id
    raw_audio = b"ID3" + b"\x00" * 8
    stored = sessions.store(session, "voice.mp3", raw_audio)
    said_audio = asyncio.run(timeline.show({"file": stored["id"], "say": "Аудіо."}))
    assert said_audio == "Аудіо."

    # Missing session file_id
    missing = asyncio.run(timeline.show({"file": "0" * 32, "kind": "image", "say": "x"}))
    assert missing

    # 2. Local .html outside heare-work
    html_file = tmp_path / "external" / "widget.html"
    html_file.parent.mkdir()
    html_file.write_text(
        "<!doctype html><html><head><style>#x{color:#fff}</style></head>"
        "<body><h3>App</h3><p id='x'>no</p>"
        "<script>document.getElementById('x').textContent='ran'</script></body></html>",
        encoding="utf-8",
    )
    said_html = asyncio.run(timeline.show({"file": str(html_file), "say": "Ось."}))
    assert said_html == "Ось."

    # 3. Local .py -> code
    py_file = tmp_path / "script.py"
    py_file.write_text("print('hello')\n", encoding="utf-8")
    said_py = asyncio.run(timeline.show({"file": str(py_file), "say": "Скрипт."}))
    assert said_py == "Скрипт."

    # 4. Local .png -> image stored in session
    png_file = tmp_path / "pic.png"
    raw_png = b"\x89PNG\r\n\x1a\n" + b"x" * 8
    png_file.write_bytes(raw_png)
    said_png = asyncio.run(timeline.show({"file": str(png_file), "say": "Картинка."}))
    assert said_png == "Картинка."

    rows = sessions.read(session)
    assert len(rows) == 4
    assert rows[0]["kind"] == "audio" and rows[0]["width"] == "s"
    assert rows[0]["artifact"]["file"] == stored["id"]
    assert rows[1]["kind"] == "html" and rows[1]["width"] == "w"
    assert rows[1]["artifact"]["label"] == "app"
    assert "<script>" in rows[1]["html"] and "<style>" in rows[1]["html"]
    assert rows[2]["kind"] == "code" and rows[2]["width"] == "w"
    assert rows[2]["artifact"]["lang"] == "py"
    assert rows[2]["artifact"]["title"] == "script.py"
    assert "print('hello')" in rows[2]["artifact"]["code"]
    assert rows[3]["kind"] == "image" and rows[3]["width"] == "w"
    assert rows[3]["artifact"]["mime"] == "image/png"
    meta, stored_path = sessions.stored(session, rows[3]["artifact"]["file"])
    assert meta["name"] == "pic.png" and stored_path.read_bytes() == raw_png


def test_show_file_refuses_restricted_paths(tmp_path, monkeypatch):
    import asyncio

    monkeypatch.setenv("HOME", str(tmp_path))
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    (ssh_dir / "id_rsa").write_text("PRIVATE", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("SECRET=123", encoding="utf-8")

    sessions = Sessions(tmp_path / "s")
    session = sessions.new()
    timeline = Timeline(sessions)

    res1 = asyncio.run(timeline.show({"file": "~/.ssh/id_rsa", "say": "x"}))
    res2 = asyncio.run(timeline.show({"file": str(env_file), "say": "x"}))
    res3 = asyncio.run(timeline.show({"file": ".env", "say": "x"}))
    assert res1 == res2 == res3
    assert res1 in ("That file cannot be shown.", "Цей файл не можна показати.")
    assert sessions.read(session) == []


def test_from_part_supports_code_and_web(tmp_path):
    sessions = Sessions(tmp_path / "s")
    session = sessions.new()
    timeline = Timeline(sessions)

    shown_code = timeline.from_part({
        "kind": "code", "code": "{\"ok\": true}", "lang": "json", "say": "Ось JSON.",
    })
    shown_web = timeline.from_part({
        "kind": "web", "url": "https://example.com/page", "title": "Page", "say": "Веб.",
    })
    rows = sessions.read(session)
    assert shown_code["shown"] == rows[0]["id"]
    assert rows[0]["kind"] == "code" and rows[0]["artifact"]["lang"] == "json"
    assert shown_web["shown"] == rows[1]["id"]
    assert rows[1]["kind"] == "web" and rows[1]["artifact"]["label"] == "web"


def test_a_part_s_card_is_a_message_the_page_draws(tmp_path):
    sessions = Sessions(tmp_path / "s")
    session = sessions.new()
    timeline = Timeline(sessions)
    shown = timeline.from_part({"kind": "html", "html": "<h3>Cat</h3><svg></svg>",
                                "say": "Ось кіт."})
    row = sessions.read(session)[0]
    assert shown["shown"] == row["id"]
    assert row["kind"] == "html" and row["text"] == "Ось кіт."
    assert row["artifact"]["title"] == "Cat"


def test_a_diff_card_from_the_hands_is_a_message_the_page_draws(tmp_path):
    from heare.reach import changes

    sessions = Sessions(tmp_path / "s")
    sessions.new()
    timeline = Timeline(sessions)
    body = changes.card([
        {"file": "src/app.py", "additions": 3, "deletions": 1,
         "patch": "-old\n+new\n", "status": "modified"},
    ])

    shown = timeline.from_part(body)
    row = sessions.read(sessions.active)[0]

    assert shown["shown"] == row["id"]
    assert row["kind"] == "html"
    assert row["text"] == "Змінив app.py: +3 −1."
    assert row["artifact"]["title"] == "app.py"
    assert "$" not in row["html"]  # nothing fetched, nothing executed
    assert '<div class="kv">' in row["html"]


def test_a_part_s_picture_is_kept_beside_the_session(tmp_path):
    import base64

    sessions = Sessions(tmp_path / "s")
    session = sessions.new()
    timeline = Timeline(sessions)
    raw = b"\x89PNG\r\n" + b"x" * 4
    timeline.from_part({"kind": "image", "name": "cat.png",
                        "data": base64.b64encode(raw).decode()})
    row = sessions.read(session)[0]
    assert row["kind"] == "image" and row["artifact"]["mime"] == "image/png"
    meta, path = sessions.stored(session, row["artifact"]["file"])
    assert meta["kind"] == "image" and path.read_bytes() == raw


def test_a_part_can_show_a_link_but_not_a_file_url(tmp_path):
    import pytest

    sessions = Sessions(tmp_path / "s")
    sessions.new()
    timeline = Timeline(sessions)
    timeline.from_part({"kind": "link", "url": "https://example.com", "title": "x"})
    with pytest.raises(ValueError):
        timeline.from_part({"kind": "link", "url": "file:///etc/passwd"})


def test_a_part_cannot_show_a_kind_the_page_does_not_draw(tmp_path):
    import pytest

    sessions = Sessions(tmp_path / "s")
    sessions.new()
    timeline = Timeline(sessions)
    with pytest.raises(ValueError):
        timeline.from_part({"kind": "smell", "html": "<p>x</p>"})
    with pytest.raises(ValueError):
        timeline.from_part({"kind": "image", "name": "cat.png", "data": "not base64!"})


def test_a_part_cannot_show_more_than_a_cap(tmp_path, monkeypatch):
    import base64

    import pytest

    from heare.api import timeline as window

    monkeypatch.setattr(window, "PART_BYTES", 4)
    sessions = Sessions(tmp_path / "s")
    sessions.new()
    timeline = Timeline(sessions)
    with pytest.raises(ValueError):
        timeline.from_part({"kind": "image", "name": "cat.png",
                            "data": base64.b64encode(b"x" * 16).decode()})


def test_clean_prevents_script_slash_space_and_nested_iframe_bypasses():
    for payload in (
        '<script/x><img src=x onerror="alert(1)">',
        '< script><img src=x onerror="alert(1)">',
        '<svg/onload="alert(1)"></svg>',
        '<if<iframe>rame src="//evil"></if</iframe>rame>',
    ):
        cleaned = clean(payload)
        assert "alert(1)" not in cleaned
        assert "<img" not in cleaned
        assert "onload" not in cleaned
        assert "onerror" not in cleaned
        assert "<script" not in cleaned.lower()
        assert "<iframe" not in cleaned.lower()


def test_show_file_handles_uploaded_session_text_code_and_html_and_enforces_cap(tmp_path, monkeypatch):
    import asyncio
    from heare.api import timeline as tl

    sessions = Sessions(tmp_path / "s")
    session = sessions.new()
    timeline = Timeline(sessions)

    html_up = sessions.store(session, "card.html", b"<h3>Hi</h3><p>ok</p>")
    py_up = sessions.store(session, "app.py", b"x = 1\n")
    txt_up = sessions.store(session, "notes.txt", b"hello world\n")

    assert asyncio.run(timeline.show({"file": html_up["id"], "say": "HTML."})) == "HTML."
    assert asyncio.run(timeline.show({"file": py_up["id"], "say": "PY."})) == "PY."
    assert asyncio.run(timeline.show({"file": txt_up["id"], "say": "TXT."})) == "TXT."

    rows = sessions.read(session)
    assert len(rows) == 3
    assert rows[0]["kind"] == "html" and "<p>ok</p>" in rows[0]["html"]
    assert rows[1]["kind"] == "code" and rows[1]["artifact"]["lang"] == "py"
    assert rows[2]["kind"] == "code" and rows[2]["artifact"]["lang"] == "txt"

    monkeypatch.setattr(tl, "MAX_HTML_BYTES", 10)
    big_html = tmp_path / "big.html"
    big_html.write_text("<p>" + "a" * 50 + "</p>", encoding="utf-8")
    err = asyncio.run(timeline.show({"file": str(big_html), "say": "Big."}))
    assert "too large" in err.lower()
    assert len(sessions.read(session)) == 3
