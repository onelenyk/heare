"""The page as a feed of messages.

A message is a session turn (``sessions.py``) and the Surface the model
draws on (``show``).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import mimetypes
import re
from pathlib import Path
from typing import AsyncIterator
from urllib.parse import urlparse

from heare.core.forms import restricted
from heare.core.i18n import _

logger = logging.getLogger("heare.api.timeline")

_TITLE = re.compile(r"<\s*h[23][^>]*>(.*?)</\s*h[23]\s*>", re.IGNORECASE | re.DOTALL)
_LIVE = re.compile(r"<script[\s>]", re.IGNORECASE)
_SCRIPT = re.compile(r"<script[\s>]", re.IGNORECASE)
_SCRIPT_TAG = re.compile(r"</?\s*script\b[^>]*>?", re.IGNORECASE)
_PAIRED = re.compile(r"<\s*(iframe|object|embed)\b.*?</\s*\1\s*>", re.IGNORECASE | re.DOTALL)
_LONE = re.compile(r"</?\s*(iframe|object|embed|link|meta|base)\b[^>]*>?", re.IGNORECASE)
_HANDLER = re.compile(r"(?:^|[\s/])on[a-z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE)
_JS_URL = re.compile(r"javascript\s*:", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")
_STYLE_BLOCK = re.compile(r"<\s*style\b.*?</\s*style\s*>", re.IGNORECASE | re.DOTALL)
_STYLE_LONE = re.compile(r"</?\s*style\b[^>]*>?", re.IGNORECASE)
_FORM = re.compile(r"</?\s*form\b[^>]*>", re.IGNORECASE)
_FETCHING = re.compile(
    r"<\s*(img|picture|source|video|audio|track|input)\b[^>]*>", re.IGNORECASE)
_ANIMATION = re.compile(
    r"<\s*(animate|animateMotion|animateTransform|set|discard)\b[^>]*>",
    re.IGNORECASE)
_URL_ATTR = re.compile(
    r"(?:^|[\s/])(?:src|href|xlink:href|action|formaction|poster|background|ping|data|srcdoc)"
    r"\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE)
_CSS_URL = re.compile(r"\burl\s*\([^)]*\)", re.IGNORECASE)

# What a hand may put before the person, and how much of it: the kinds the
# page draws, the card's own length, and a file kept beside the session.
PART_KINDS = ("html", "code", "link", "web", "image", "audio", "video")
PART_HTML = 200_000
PART_BYTES = 4_000_000
PART_NAME = 120
PAGE_CHARS = PART_HTML
MAX_HTML_BYTES = 2 * 1024 * 1024

_MEDIA_EXTS: dict[str, str] = {
    ".png": "image", ".jpg": "image", ".jpeg": "image",
    ".webp": "image", ".gif": "image", ".svg": "image",
    ".mp3": "audio", ".wav": "audio", ".m4a": "audio", ".ogg": "audio",
    ".mp4": "video", ".webm": "video", ".mov": "video",
}
_MEDIA_MIMES: dict[str, str] = {
    ".webp": "image/webp", ".svg": "image/svg+xml",
    ".m4a": "audio/mp4", ".ogg": "audio/ogg",
    ".webm": "video/webm", ".mov": "video/quicktime",
}


def _drop_url(attribute: re.Match[str]) -> str:
    value = attribute.group(1).strip("\"'")
    return attribute.group(0) if value.startswith("#") else ""


def _css_block(block: re.Match[str]) -> str:
    return _JS_URL.sub("", block.group(0))


def clean(html: str) -> str:
    """Strip unsafe tags/attributes; cards with <script> run in a sealed iframe."""
    live = bool(_SCRIPT.search(html))
    for _step in range(5):
        updated = _LONE.sub("", _PAIRED.sub("", html))
        if updated == html:
            break
        html = updated
    if live:
        html = _STYLE_BLOCK.sub(_css_block, html)
    else:
        html = _STYLE_LONE.sub("", _STYLE_BLOCK.sub("", html))
        html = _SCRIPT_TAG.sub("", html)
    html = _FORM.sub("", _ANIMATION.sub("", html))
    if not live:
        html = _FETCHING.sub("", html)
        html = _HANDLER.sub("", html)
        html = _URL_ATTR.sub(_drop_url, html)
        html = _CSS_URL.sub("", html)
    return _JS_URL.sub("", html)


def _read_bounded(path: Path, limit: int) -> bytes:
    with path.open("rb") as handle:
        return handle.read(limit)


def _text(html: str) -> str:
    html = re.sub(r"<\s*(script|style)\b.*?</\s*\1\s*>", " ", html, flags=re.I | re.S)
    return re.sub(r"\s+", " ", _TAG.sub(" ", html)).strip()


def _title(html: str) -> str:
    found = _TITLE.search(html)
    return clean("".join(found.groups())).strip() if found else ""


def _label(html: str) -> str:
    low = html.lower()
    if "<table" in low:
        return "table"
    if "<script" in low:
        return "game"
    return "card"


def _part_bytes(body: dict) -> tuple[bytes, str]:
    """The part's file, decoded and named; too much is refused, not kept."""
    name = Path(str(body.get("name") or "file").replace("\\", "/")).name[:PART_NAME]
    said = str(body.get("data") or "")
    if not said:
        raise ValueError("no file")
    if len(said) > (PART_BYTES + 2) * 4 // 3:
        raise ValueError("the file is too large")
    try:
        raw = base64.b64decode(said, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("the file is not base64") from None
    if len(raw) > PART_BYTES:
        raise ValueError("the file is too large")
    return raw, name or "file"


def _infer_media_kind(kind_hint: str, mime: str, stored_kind: str, name: str) -> str | None:
    if kind_hint in ("image", "audio", "video"):
        return kind_hint
    prefix = mime.split("/", 1)[0].lower() if "/" in mime else ""
    if prefix in ("image", "audio", "video"):
        return prefix
    if stored_kind in ("image", "audio", "video"):
        return stored_kind
    return _MEDIA_EXTS.get(Path(name).suffix.lower())


def _verb(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required}}}


_SHOW = _verb(
    "show",
    "Put a card in the chat — the heare page in the browser. Use it by "
    "yourself, without being asked, when something is better seen than heard "
    "(a list, steps, a table, numbers, code, a diff, a file, a link or media) "
    "or the person wants something to keep an eye on. Not for small talk or a "
    "one-line answer. The gist goes in `say`, the detail in the card. Pass one "
    "of `html`, `code`, `url`, or `file`: "
    "(1) `html`: a fragment (not a whole document; start with <h3>title</h3>; "
    "helpers: class=\"big\", \"muted\", \"row\", \"meter\" with "
    "style=\"--v:0.42\", \"pill\"), or a live card with one <script> and "
    "optional <style> running in a sealed frame (canvas, requestAnimationFrame, "
    "CSS animation, public fetch, and heare.get('system'|'state'|'tasks')); "
    "without a script <style> is dropped. "
    "(2) `code`: source code, JSON, or a git diff in a code card (set `lang`). "
    "(3) `url`: an http:// or https:// link card, or an interactive embedded "
    "mini-browser card when `embed` is true. "
    "(4) `file`: a session file id or a local file path (.html app, code/text, "
    "or image/audio/video).",
    {
        "say": {"type": "string", "description": "One short sentence to say aloud."},
        "html": {"type": "string", "description": "HTML fragment or live <script>/<style> app."},
        "code": {"type": "string", "description": "Source code, JSON, or git diff to display in a code card."},
        "lang": {"type": "string", "description": "Optional language or format for `code`, e.g. python, js, diff, json."},
        "file": {"type": "string", "description": "Session file id or local path to an .html, code/text, or media file."},
        "url": {"type": "string", "description": "An http:// or https:// URL."},
        "embed": {"type": "boolean", "default": False,
                  "description": "When true with `url`, embed as an interactive mini-browser card (web); otherwise a compact link card."},
        "kind": {"type": "string", "enum": ["html", "web", "link", "code", "image", "audio", "video"],
                 "description": "Optional explicit card kind hint."},
        "title": {"type": "string", "description": "Optional short title for the card and the dock."},
        "width": {"type": "string", "enum": ["s", "w"],
                  "description": "s: the reading column; w: the whole panel."},
        "label": {"type": "string", "description": "Optional short badge, e.g. table, weather, game, app."},
    },
    ["say"],
)


class Timeline:
    """The page's feed.

    It is a Surface (for ``show``) and an Output (the page is
    a channel, but Screen still speaks the replies; ``say`` here is quiet)."""

    name = "page"
    abilities: frozenset[str] = frozenset()
    speaking = False

    def __init__(self, sessions, emit=None) -> None:
        self._sessions = sessions
        self._emit = emit

    # -- the feed ---------------------------------------------------------

    def view(self) -> list[dict]:
        return self._sessions.read(self._sessions.active)

    def post(self, role: str, text: str, **fields: object) -> dict:
        return self._sessions.add(self._sessions.active, role, text, **fields)

    def patch(self, n: int, **fields: object) -> dict | None:
        return self._sessions.patch(self._sessions.active, n, **fields)

    def withdraw(self, n: int) -> dict | None:
        return self._sessions.patch(self._sessions.active, n, status="withdrawn")

    def from_part(self, body: dict) -> dict:
        """A card a hand asked for: the messages the voice may make, and for
        a file the part's own bytes kept beside the session.

        Raises ``ValueError`` for a kind, a size or an address the page cannot
        show; the part hears one sentence, the person sees nothing."""
        kind = str(body.get("kind") or "").strip()
        if kind not in PART_KINDS:
            raise ValueError("no such kind")
        say = str(body.get("say") or "").strip()[:400]
        title = str(body.get("title") or "").strip()[:200]
        width = "w" if str(body.get("width") or "") == "w" else "s"
        session = self._sessions.active
        if kind == "html":
            html = clean(str(body.get("html") or ""))
            if not html.strip():
                raise ValueError("nothing to show")
            if len(html) > PART_HTML:
                raise ValueError("the card is too long")
            label = str(body.get("label") or "").strip()[:40] or _label(html)
            message = self._add_html(session, html, say=say, title=title,
                                     width=width, label=label)
            return self._shown(message)
        if kind == "code":
            code = str(body.get("code") or "")
            if not code.strip():
                raise ValueError("nothing to show")
            if len(code) > PART_HTML:
                raise ValueError("the card is too long")
            lang = str(body.get("lang") or "").strip()[:40]
            label = str(body.get("label") or "").strip()[:40]
            eff_width = "s" if str(body.get("width") or "") == "s" else "w"
            message = self._add_code(session, code, say=say, title=title,
                                     lang=lang, width=eff_width, label=label)
            return self._shown(message)
        if kind in ("link", "web"):
            url = str(body.get("url") or "").strip()
            if not re.match(r"^https?://", url, re.IGNORECASE):
                raise ValueError("only http and https links")
            label = str(body.get("label") or "").strip()[:40]
            eff_width = "s" if str(body.get("width") or "") == "s" else "w"
            message = self._add_url(session, url, embed=(kind == "web"),
                                    say=say, title=title, width=eff_width, label=label)
            return self._shown(message)
        raw, name = _part_bytes(body)
        meta = self._sessions.store(session, name, raw)
        message = self._add_media(session, kind, meta["id"], meta["name"],
                                  mime=mimetypes.guess_type(name)[0] or "",
                                  say=say, title=title,
                                  width="s" if kind == "audio" else "w")
        return self._shown(message)

    def _add_html(self, session: str, html: str, *, say: str = "", title: str = "",
                  width: str = "", label: str = "") -> dict:
        eff_label = label or _label(html)
        eff_title = title or _title(html) or eff_label
        eff_width = width if width in ("s", "w") else (
            "w" if eff_label in ("table", "weather", "game") else "s")
        return self._sessions.add(
            session, "assistant", say or _text(html)[:400], kind="html",
            html=html, width=eff_width,
            artifact={"label": eff_label, "title": eff_title,
                      "live": bool(_LIVE.search(html))})

    def _add_code(self, session: str, code: str, *, say: str = "", title: str = "",
                  lang: str = "", width: str = "", label: str = "") -> dict:
        clipped = code[:PAGE_CHARS]
        eff_label = label or lang or "code"
        eff_title = title or lang or "code"
        eff_width = width if width in ("s", "w") else "w"
        return self._sessions.add(
            session, "assistant", say or eff_title, kind="code", width=eff_width,
            artifact={"label": eff_label, "title": eff_title,
                      "lang": lang, "code": clipped})

    def _add_url(self, session: str, url: str, *, embed: bool = False,
                 say: str = "", title: str = "", width: str = "", label: str = "") -> dict:
        host = urlparse(url).netloc
        if embed:
            eff_title = title or host or url
            eff_width = width if width in ("s", "w") else "w"
            return self._sessions.add(
                session, "assistant", say or eff_title, kind="web", width=eff_width,
                artifact={"url": url, "title": eff_title, "host": host,
                          "label": label or "web"})
        eff_title = title or url
        eff_width = width if width in ("s", "w") else "s"
        return self._sessions.add(
            session, "assistant", say or eff_title, kind="link", width=eff_width,
            artifact={"url": url, "title": eff_title, "host": host})

    def _add_media(self, session: str, kind: str, file_id: str, name: str, *,
                   mime: str = "", say: str = "", title: str = "", width: str = "") -> dict:
        eff_title = title or name
        eff_width = width if width in ("s", "w") else ("s" if kind == "audio" else "w")
        return self._sessions.add(
            session, "assistant", say or eff_title, kind=kind, width=eff_width,
            artifact={"file": file_id, "name": name, "mime": mime, "title": eff_title})

    @staticmethod
    def _shown(message: dict) -> dict:
        if not message.get("id"):
            raise ValueError("no session")
        return {"shown": message["id"]}

    # -- the Surface and the Output --------------------------------------

    def context(self) -> str:
        shown = [m for m in self._sessions.read(self._sessions.active)
                 if m["kind"] != "text" and m["status"] != "withdrawn"]
        if not shown:
            return ""
        lines = []
        for message in shown[-8:]:
            artifact = message.get("artifact") or {}
            label = artifact.get("label") or message["kind"]
            lines.append(f"- {message['id']} [{label}] {message['width']}: "
                         f"{message['text'][:120]}")
        return ("What the page shows, newest last (ids are for pins and width):\n"
                + "\n".join(lines))[:900]

    def verbs(self) -> list[tuple[dict, object]]:
        return [(_SHOW, self._show)]

    async def _show(self, arguments: dict) -> str:
        say = str(arguments.get("say") or "").strip()
        title = str(arguments.get("title") or "").strip()
        label = str(arguments.get("label") or "").strip()
        width = str(arguments.get("width") or "").strip()
        kind_hint = str(arguments.get("kind") or "").strip()
        session = self._sessions.active

        html_arg = str(arguments.get("html") or "")
        if html_arg.strip():
            html = clean(html_arg)
            if not html.strip():
                return _("Nothing to show.")
            self._add_html(session, html[:PAGE_CHARS], say=say, title=title,
                           width=width, label=label)
            return say or _("It is on the page.")

        code_arg = str(arguments.get("code") or "")
        if code_arg.strip():
            lang = str(arguments.get("lang") or "").strip()
            self._add_code(session, code_arg, say=say, title=title,
                           lang=lang, width=width, label=label)
            return say or _("It is on the page.")

        url_arg = str(arguments.get("url") or "").strip()
        if url_arg:
            if not re.match(r"^https?://", url_arg, re.IGNORECASE):
                return _("That link cannot be shown.")
            embed = bool(arguments.get("embed")) or kind_hint == "web"
            self._add_url(session, url_arg, embed=embed, say=say,
                          title=title, width=width, label=label)
            return say or _("It is on the page.")

        file_arg = str(arguments.get("file") or "").strip()
        if file_arg:
            return await self._show_file(
                session, file_arg, say=say, title=title, width=width,
                label=label, kind_hint=kind_hint,
                lang=str(arguments.get("lang") or "").strip(),
            )

        return _("Nothing to show.")

    async def _show_text_or_html_path(
        self, session: str, path: Path, *, name: str,
        say: str, title: str, width: str, label: str, kind_hint: str, lang: str,
    ) -> str:
        suffix = Path(name).suffix.lower()
        if suffix in (".html", ".htm") and kind_hint != "code":
            try:
                raw = await asyncio.to_thread(_read_bounded, path, MAX_HTML_BYTES + 1)
            except OSError:
                return _("That file cannot be shown.")
            if len(raw) > MAX_HTML_BYTES:
                return "The HTML file is too large to show (max 2 MB)."
            raw_html = raw.decode("utf-8", errors="replace")[:PAGE_CHARS]
            html = clean(raw_html)
            if not html.strip():
                return _("Nothing to show.")
            self._add_html(session, html, say=say, title=title or Path(name).stem,
                           width=width if width in ("s", "w") else "w",
                           label=label or "app")
            return say or _("It is on the page.")

        try:
            raw_bytes = await asyncio.to_thread(_read_bounded, path, PAGE_CHARS * 4)
        except OSError:
            return _("That file cannot be shown.")
        if b"\x00" in raw_bytes:
            return _("That file cannot be shown.")
        code_text = raw_bytes.decode("utf-8", errors="replace")[:PAGE_CHARS]
        if not code_text.strip():
            return _("Nothing to show.")
        eff_lang = lang or suffix.lstrip(".")
        self._add_code(session, code_text, say=say, title=title or name,
                       lang=eff_lang, width=width, label=label)
        return say or _("It is on the page.")

    async def _show_file(self, session: str, file_arg: str, *, say: str, title: str,
                         width: str, label: str, kind_hint: str, lang: str) -> str:
        found = self._sessions.stored(session, file_arg)
        if found is not None:
            meta, path = found
            mime = str(meta.get("mime") or mimetypes.guess_type(meta["name"])[0] or "")
            media_kind = _infer_media_kind(kind_hint, mime, meta.get("kind", ""), meta["name"])
            if media_kind is not None:
                self._add_media(session, media_kind, file_arg, meta["name"],
                                mime=mime, say=say, title=title, width=width)
                return say or _("It is on the page.")
            return await self._show_text_or_html_path(
                session, path, name=meta["name"], say=say, title=title,
                width=width, label=label, kind_hint=kind_hint, lang=lang,
            )

        if restricted(file_arg):
            return _("That file cannot be shown.")
        try:
            path = Path(file_arg).expanduser().resolve()
        except OSError:
            return _("That file cannot be shown.")
        if restricted(str(path)):
            return _("That file cannot be shown.")
        if not path.is_file():
            return _("That file is not in this conversation.")

        suffix = path.suffix.lower()
        media_kind = _MEDIA_EXTS.get(suffix)
        if media_kind is not None:
            try:
                raw = await asyncio.to_thread(_read_bounded, path, PART_BYTES + 1)
            except OSError:
                return _("That file cannot be shown.")
            if not raw or len(raw) > PART_BYTES:
                return _("That file cannot be shown.")
            meta = self._sessions.store(session, path.name, raw)
            mime = mimetypes.guess_type(path.name)[0] or _MEDIA_MIMES.get(suffix, "")
            self._add_media(session, media_kind, meta["id"], meta["name"],
                            mime=mime, say=say, title=title, width=width)
            return say or _("It is on the page.")

        return await self._show_text_or_html_path(
            session, path, name=path.name, say=say, title=title,
            width=width, label=label, kind_hint=kind_hint, lang=lang,
        )

    async def say(self, pieces: AsyncIterator[str]) -> str:
        async for piece in pieces:
            pass
        return "done"

    def pause(self) -> None: ...

    def resume(self) -> None: ...

    def stop(self) -> None: ...
