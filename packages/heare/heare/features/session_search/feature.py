"""Session search tool over ``heare.db`` and confirmed facts.

Supports four deterministic modes with zero extra LLM calls:
- ``query``: FTS5 search over transcripts + confirmed facts
- ``when``: date/range slice (``today``, ``yesterday``, ``7d``, ``YYYY-MM-DD``)
- ``session_id`` + ``around_message_id`` + ``window``: anchored scroll window
- no arguments: overview of recent sessions
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

NAME = "session_search"
ABOUT = "Search past conversation sessions and confirmed facts."
NEEDS = ("memory",)


def _fmt_ts(ts: float) -> str:
    if not ts:
        return "unknown"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _clip(text: str, limit: int = 180) -> str:
    one_line = " ".join(str(text or "").split())
    if len(one_line) <= limit:
        return one_line
    return one_line[: limit - 1].rstrip() + "…"


def _extractive_summary(messages: list[dict[str, Any]], facts: list[dict[str, Any]]) -> str:
    """Deterministic extractive summary without an LLM call."""
    parts: list[str] = []
    if facts:
        fact_bits = [f"{f['predicate']}: {_clip(f['value'], 80)}" for f in facts[:3]]
        parts.append("Facts: " + "; ".join(fact_bits))
    if messages:
        first_ts = min(m.get("ts", 0.0) for m in messages)
        last_ts = max(m.get("ts", 0.0) for m in messages)
        parts.append(
            f"Found {len(messages)} message(s) between {_fmt_ts(first_ts)} and {_fmt_ts(last_ts)}."
        )
    return " ".join(parts) if parts else "No matching session entries found."


async def run(memory: Any, arguments: dict[str, Any]) -> str:
    """Execute ``session_search`` over ``Book.search_sessions`` (or fallback to ``recall``)."""
    query = str(arguments.get("query") or "").strip()
    when = str(arguments.get("when") or "").strip()
    raw_sid = arguments.get("session_id")
    raw_anchor = arguments.get("around_message_id")
    window = int(arguments.get("window") or 5)
    limit = max(1, min(int(arguments.get("limit") or 8), 20))

    session_id = int(raw_sid) if raw_sid is not None and str(raw_sid).strip() != "" else None
    around_id = (
        int(raw_anchor) if raw_anchor is not None and str(raw_anchor).strip() != "" else None
    )

    if not hasattr(memory, "search_sessions"):
        if query or when:
            return str(await memory.recall(query, when))
        return "No session index available."

    result = await memory.search_sessions(
        query=query,
        when=when,
        session_id=session_id,
        around_message_id=around_id,
        window=window,
        limit=limit,
    )

    mode = result.get("mode", "search")
    if mode == "recent":
        sessions = result.get("sessions") or []
        if not sessions:
            return "No recent sessions recorded."
        lines = ["Recent sessions:"]
        for s in sessions:
            lines.append(
                f"- session #{s['session_id']} ({_fmt_ts(s['first_ts'])}..{_fmt_ts(s['last_ts'])}, "
                f"{s['count']} msgs, ids {s['first_message_id']}..{s['last_message_id']}): "
                f"{_clip(s.get('preview', ''), 120)}"
            )
        return "\n".join(lines)

    messages = result.get("messages") or []
    facts = result.get("facts") or []
    summary = _extractive_summary(messages, facts)
    lines = [summary]
    if facts:
        lines.append("Confirmed facts:")
        for f in facts:
            lines.append(f"- [{f.get('predicate', 'note')}] {_clip(f.get('text', f.get('value', '')), 140)}")
    if messages:
        lines.append("Messages:")
        for m in messages:
            lines.append(
                f"- [s:{m.get('session_id', 0)} m:{m.get('id', 0)} {_fmt_ts(m.get('ts', 0.0))} "
                f"{m.get('role', 'user')}] {_clip(m.get('text', ''), 180)}"
            )
    return "\n".join(lines)


async def setup(k: Any) -> dict[str, Any]:
    memory = k.service("memory")

    async def run_tool(call: Any, args: dict[str, Any]) -> str:
        return await run(memory, args)

    return {
        "tools": [
            {
                "name": "session_search",
                "model": "session_search",
                "about": (
                    "Search past conversation sessions and confirmed facts. Supports "
                    "keyword FTS5 query, date filter (today, yesterday, 7d, YYYY-MM-DD), "
                    "anchored scroll (session_id + around_message_id + window), or "
                    "no arguments to list recent sessions."
                ),
                "params": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Keywords to search."},
                        "when": {
                            "type": "string",
                            "description": "Time range: today, yesterday, 7d, or YYYY-MM-DD.",
                        },
                        "session_id": {"type": "integer", "description": "Session id to scroll."},
                        "around_message_id": {
                            "type": "integer",
                            "description": "Anchor message id inside the session.",
                        },
                        "window": {
                            "type": "integer",
                            "description": "Messages before and after anchor (default 5).",
                        },
                    },
                    "required": [],
                },
                "effect": "local",
                "tier": "read",
                "toolsets": ["voice", "research", "minimal"],
                "run": run_tool,
            }
        ]
    }
