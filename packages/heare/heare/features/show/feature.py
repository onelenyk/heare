"""Show cards, code, media, files, and links in the chat."""

from __future__ import annotations

from typing import Any

NAME = "show"
ABOUT = "Put cards in the chat."
NEEDS = ("show",)

_SHOW_DESCRIPTION = (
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
    "or image/audio/video)."
)

_SHOW_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "say": {"type": "string", "description": "One short sentence to say aloud."},
        "html": {"type": "string", "description": "HTML fragment or live <script>/<style> app."},
        "code": {"type": "string", "description": "Source code, JSON, or git diff to display in a code card."},
        "lang": {"type": "string", "description": "Optional language or format for `code`, e.g. python, js, diff, json."},
        "file": {"type": "string", "description": "Session file id or local path to an .html, code/text, or media file."},
        "url": {"type": "string", "description": "An http:// or https:// URL."},
        "embed": {
            "type": "boolean",
            "default": False,
            "description": "When true with `url`, embed as an interactive mini-browser card (web); otherwise a compact link card.",
        },
        "kind": {
            "type": "string",
            "enum": ["html", "web", "link", "code", "image", "audio", "video"],
            "description": "Optional explicit card kind hint.",
        },
        "title": {"type": "string", "description": "Optional short title for the card and the dock."},
        "width": {
            "type": "string",
            "enum": ["s", "w"],
            "description": "s: the reading column; w: the whole panel.",
        },
        "label": {"type": "string", "description": "Optional short badge, e.g. table, weather, game, app."},
    },
    "required": ["say"],
}


async def setup(k: Any) -> dict[str, Any]:
    show = k.service("show")

    async def run(call: Any, args: dict[str, Any]) -> str:
        return await show.show(args)

    return {
        "tools": [
            {
                "name": "show",
                "model": "show",
                "about": _SHOW_DESCRIPTION,
                "params": _SHOW_PARAMETERS,
                "effect": "local",
                "tier": "read",
                "toolsets": ["voice", "work"],
                "acknowledging": True,
                "run": run,
            },
        ]
    }
