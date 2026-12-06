"""The page as a feed of messages.

A message is a session turn (``sessions.py``) and the Surface the model
draws on (``show``, ``show_link``, ``show_media``, ``show_page``).
"""

from __future__ import annotations

import base64
import binascii
import logging
import mimetypes
import re
from pathlib import Path
from typing import AsyncIterator
from urllib.parse import urlparse

from heare.core.i18n import _

logger = logging.getLogger("heare.api.timeline")

_TITLE = re.compile(r"<\s*h[23][^>]*>(.*?)</\s*h[23]\s*>", re.IGNORECASE | re.DOTALL)
_LIVE = re.compile(r"<\s*script\b", re.IGNORECASE)
_SCRIPT = re.compile(r"<\s*script\b", re.IGNORECASE)
_PAIRED = re.compile(r"<\s*(iframe|object|embed)\b.*?</\s*\1\s*>", re.IGNORECASE | re.DOTALL)
_LONE = re.compile(r"</?\s*(iframe|object|embed|link|meta|base)\b[^>]*>?", re.IGNORECASE)
_HANDLER = re.compile(r"\son[a-z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE)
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
    r"\s(?:src|href|xlink:href|action|formaction|poster|background|ping|data)"
    r"\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE)
_CSS_URL = re.compile(r"\burl\s*\([^)]*\)", re.IGNORECASE)

# What a hand may put before the person, and how much of it: the kinds the
# page draws, the card's own length, and a file kept beside the session.
PART_KINDS = ("html", "link", "image", "audio", "video")
PART_HTML = 200_000
PART_BYTES = 4_000_000
PART_NAME = 120


def _drop_url(attribute: re.Match[str]) -> str:
    value = attribute.group(1).strip("\"'")
    return attribute.group(0) if value.startswith("#") else ""


def _css_block(block: re.Match[str]) -> str:
    return _JS_URL.sub("", block.group(0))


def clean(html: str) -> str:
    """Strip unsafe tags/attributes; cards with <script> run in a sealed iframe."""
    live = bool(_SCRIPT.search(html))
    html = _LONE.sub("", _PAIRED.sub("", html))
    if live:
        html = _STYLE_BLOCK.sub(_css_block, html)
    else:
        html = _STYLE_LONE.sub("", _STYLE_BLOCK.sub("", html))
    html = _FORM.sub("", _ANIMATION.sub("", html))
    if not live:
        html = _FETCHING.sub("", html)
        html = _HANDLER.sub("", html)
        html = _URL_ATTR.sub(_drop_url, html)
        html = _CSS_URL.sub("", html)
    return _JS_URL.sub("", html)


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


def _verb(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required}}}


_SHOW = _verb(
    "show",
    "Put a card in the chat — the heare page in the browser. Use it by "
    "yourself, without being asked, when something is better seen than heard "
    "(a list, steps, a table, numbers, code) or the person wants something to "
    "keep an eye on. Not for small talk or a one-line answer. The gist goes in "
    "`say`, the detail in the card. A fragment, not a whole document; start "
    "with <h3>title</h3>. Helpers: class=\"big\", \"muted\", \"row\", "
    "\"meter\" with style=\"--v:0.42\", \"pill\". A live card carries "
    "one <script> and may bring its own <style>: it runs in a sealed frame "
    "of its own — canvas, requestAnimationFrame, CSS animation and fetch of "
    "public services work, and heare.get('system'|'state'|'tasks') reads "
    "this machine. Without a script a <style> is dropped. To show a page or "
    "a mini app, pass its HTML and JS in `html`.",
    {
        "html": {"type": "string", "description": "The card's HTML."},
        "title": {"type": "string", "description": "A short title for the card and the dock."},
        "say": {"type": "string", "description": "One short sentence to say aloud."},
        "width": {"type": "string", "enum": ["s", "w"],
                  "description": "s: the reading column (default); w: the whole panel."},
        "label": {"type": "string", "description": "Optional short kind, e.g. table, weather, game."},
    },
    ["html", "say"],
)
_SHOW_LINK = _verb(
    "show_link",
    "Show a web link as a card in the chat. Only http:// or https:// links.",
    {"url": {"type": "string"}, "title": {"type": "string"},
     "say": {"type": "string", "description": "One short sentence to say aloud."}},
    ["url", "say"],
)
_SHOW_MEDIA = _verb(
    "show_media",
    "Show a file that is in this conversation as a card: an image, an audio "
    "recording or a video.",
    {"file": {"type": "string", "description": "The file id from this conversation."},
     "kind": {"type": "string", "enum": ["image", "audio", "video"]},
     "title": {"type": "string"},
     "say": {"type": "string", "description": "One short sentence to say aloud."}},
    ["file", "kind", "say"],
)


_SHOW_PAGE = _verb(
    "show_page",
    "Show a page the hands built on this Mac, in the chat. `file` is an "
    ".html under ~/heare-work — a relative path there, or an absolute one "
    "inside it. The page runs in the same sealed frame as a live card: its "
    "CSS, images and script work; it cannot reach memory, keys or the "
    "conversation. Use it after the hands have written the page.",
    {"file": {"type": "string",
              "description": "An .html under ~/heare-work, e.g. 'my-app/index.html'."},
     "title": {"type": "string", "description": "A short title for the card and the dock."},
     "say": {"type": "string", "description": "One short sentence to say aloud."},
     "width": {"type": "string", "enum": ["s", "w"],
               "description": "s: the reading column; w: the whole panel (default)."}},
    ["file", "say"],
)
# The hands write here; nothing else is reachable through show_page.
PAGE_ROOT = "heare-work"
PAGE_CHARS = 200_000


class Timeline:
    """The page's feed.

    It is a Surface (for ``show*``) and an Output (the page is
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
            message = self._sessions.add(
                session, "assistant", say or _text(html)[:400], kind="html",
                html=html, width=width,
                artifact={"label": label, "title": title or _title(html) or label,
                          "live": bool(_LIVE.search(html))})
            return self._shown(message)
        if kind == "link":
            url = str(body.get("url") or "").strip()
            if not re.match(r"^https?://", url, re.IGNORECASE):
                raise ValueError("only http and https links")
            message = self._sessions.add(
                session, "assistant", say or title or url, kind="link", width="s",
                artifact={"url": url, "title": title or url,
                          "host": urlparse(url).netloc})
            return self._shown(message)
        raw, name = _part_bytes(body)
        meta = self._sessions.store(session, name, raw)
        message = self._sessions.add(
            session, "assistant", say or title or meta["name"], kind=kind,
            width="s" if kind == "audio" else "w",
            artifact={"file": meta["id"], "name": meta["name"],
                      "mime": mimetypes.guess_type(name)[0] or "",
                      "title": title or meta["name"]})
        return self._shown(message)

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
        return [(_SHOW, self._show), (_SHOW_LINK, self._show_link),
                (_SHOW_MEDIA, self._show_media), (_SHOW_PAGE, self._show_page)]

    async def _show(self, arguments: dict) -> str:
        html = clean(str(arguments.get("html", "")))
        if not html.strip():
            return _("Nothing to show.")
        say = str(arguments.get("say", "")).strip()
        label = str(arguments.get("label", "")).strip() or _label(html)
        title = str(arguments.get("title", "")).strip() or _title(html) or label
        width = str(arguments.get("width", "")).strip()
        if width not in ("s", "w"):
            width = "w" if label in ("table", "weather", "game") else "s"
        self._sessions.add(self._sessions.active, "assistant", say or _text(html)[:400],
                           kind="html", html=html, width=width,
                           artifact={"label": label, "title": title,
                                     "live": bool(_LIVE.search(html))})
        return say or _("It is on the page.")

    async def _show_link(self, arguments: dict) -> str:
        url = str(arguments.get("url", "")).strip()
        if not re.match(r"^https?://", url, re.IGNORECASE):
            return _("That link cannot be shown.")
        title = str(arguments.get("title", "")).strip() or url
        say = str(arguments.get("say", "")).strip()
        self._sessions.add(self._sessions.active, "assistant", say or title,
                           kind="link", width="s",
                           artifact={"url": url, "title": title,
                                     "host": urlparse(url).netloc})
        return say or _("It is on the page.")

    async def _show_media(self, arguments: dict) -> str:
        file_id = str(arguments.get("file", ""))
        kind = str(arguments.get("kind", "")).strip()
        found = self._sessions.stored(self._sessions.active, file_id)
        if found is None or kind not in ("image", "audio", "video"):
            return _("That file is not in this conversation.")
        meta, _path = found
        title = str(arguments.get("title", "")).strip() or meta["name"]
        say = str(arguments.get("say", "")).strip()
        self._sessions.add(self._sessions.active, "assistant", say or title,
                           kind=kind, width="s" if kind == "audio" else "w",
                           artifact={"file": file_id, "name": meta["name"],
                                     "mime": meta.get("mime", ""), "title": title})
        return say or _("It is on the page.")

    async def _show_page(self, arguments: dict) -> str:
        root = (Path.home() / PAGE_ROOT).resolve()
        raw = str(arguments.get("file", "")).strip()
        if not raw:
            return _("Which page?")
        try:
            path = Path(raw).expanduser()
            path = (path if path.is_absolute() else root / path).resolve()
            path.relative_to(root)
        except (OSError, ValueError):
            return _("That page is not under ~/heare-work.")
        if not path.is_file():
            return _("I cannot find that page.")
        if path.suffix.lower() not in (".html", ".htm"):
            return _("Only an HTML page can be shown.")
        try:
            html = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return _("I cannot read that page.")
        if not html.strip():
            return _("The page is empty.")
        if len(html) > PAGE_CHARS:
            return _("That page is too big to show.")
        say = str(arguments.get("say", "")).strip()
        title = str(arguments.get("title", "")).strip() or path.stem
        width = str(arguments.get("width", "")).strip()
        return await self._show({
            "html": html, "say": say or title, "title": title,
            "width": width if width in ("s", "w") else "w", "label": "app",
        })

    async def say(self, pieces: AsyncIterator[str]) -> str:
        async for piece in pieces:
            pass
        return "done"

    def pause(self) -> None: ...

    def resume(self) -> None: ...

    def stop(self) -> None: ...
