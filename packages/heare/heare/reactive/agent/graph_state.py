"""Graph state, static/dynamic context split, compaction, and loop guard.

Kept free of top-level ``langchain`` / ``langgraph`` imports so importing
``heare.model`` never delays ``/health`` or core startup.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path
from typing import Any

_SUMMARY_CHAR_LIMIT = 2400
_HANDOFF_CHAR_LIMIT = 1800
_COMPACTION_TRANSCRIPT_LIMIT = 12_000
_COMPACTION_TIMEOUT_S = 15.0
_NUDGE_COOLDOWN_TURNS = 5
_NUDGE_MAX_PER_SESSION = 2
_GREETING_RE = re.compile(
    r"^\s*(hi|hey|hello|yo|ok|okay|thanks|thank you|bye|goodbye|yes|no|yep|nope)[!.\s]*$",
    re.I,
)

DYNAMIC_BOUNDARY = "<!-- DYNAMIC -->"

_STATIC_TRAILING_BLOCKS = (
    ("[settled facts", "[/settled facts]"),
    ("[confirmed facts", "[/confirmed facts]"),
    ("[local skills]", "[/local skills]"),
)

_DYNAMIC_EXTERNAL_PREFIXES = (
    "[state]",
    "[notes]",
    "[inner]",
    "[found in memory",
    "[around now",
    "The canvas (the heare page in the browser)",
    "What the page shows",
    "The system's record of work",
    "A permission question waits",
    "Sound is playing nearby",
    "The person said the next line in the room,",
)


def _matches_any_prefix(text: str, prefixes: tuple[str, ...]) -> bool:
    return any(text.startswith(prefix) for prefix in prefixes)


def _matching_static_block(text: str) -> tuple[str, str] | None:
    for prefix, close_tag in _STATIC_TRAILING_BLOCKS:
        if text.startswith(prefix):
            return prefix, close_tag
    return None


def split_system_context(system_text: str) -> tuple[str, str]:
    """Split a system prompt into a byte-static prefix and dynamic tail.

    ``persona.prompt()`` places ``DYNAMIC_BOUNDARY`` between static rules and
    volatile runtime context (clock, ``mood``, ``My body``, ``Now``). Static
    blocks appended later by ``Core.system()`` (``[settled facts``,
    ``[confirmed facts``, ``[local skills]``) remain in the static prefix for
    prompt caching; volatile external blocks route to ``[state]...[/state]``.
    """
    if not system_text:
        return "", ""

    normalized = system_text.replace(DYNAMIC_BOUNDARY, f"\n\n{DYNAMIC_BOUNDARY}\n\n")
    static_blocks: list[str] = []
    dynamic_blocks: list[str] = []
    in_dynamic = False
    active_static_close: str | None = None

    for block in normalized.split("\n\n"):
        stripped = block.strip()
        if not stripped:
            continue
        if stripped == DYNAMIC_BOUNDARY:
            in_dynamic = True
            active_static_close = None
            continue
        if in_dynamic:
            if active_static_close is not None:
                if (
                    _matches_any_prefix(stripped, _DYNAMIC_EXTERNAL_PREFIXES)
                    or _matching_static_block(stripped) is not None
                ):
                    active_static_close = None
                else:
                    static_blocks.append(stripped)
                    if active_static_close in stripped:
                        active_static_close = None
                    continue
            matched_static = _matching_static_block(stripped)
            if matched_static is not None:
                static_blocks.append(stripped)
                if matched_static[1] not in stripped:
                    active_static_close = matched_static[1]
            else:
                dynamic_blocks.append(stripped)
        elif _matches_any_prefix(stripped, _DYNAMIC_EXTERNAL_PREFIXES):
            dynamic_blocks.append(stripped)
        else:
            static_blocks.append(stripped)

    static_part = "\n\n".join(static_blocks)
    if not dynamic_blocks:
        return static_part, ""
    dynamic_joined = "\n\n".join(dynamic_blocks)
    if not dynamic_joined.startswith("[state]"):
        dynamic_joined = f"[state]\n{dynamic_joined}\n[/state]"
    return static_part, dynamic_joined


def canonical_tool_args(arguments: object) -> str:
    """Return canonical JSON for tool arguments so cycle detection is order-independent."""
    if isinstance(arguments, str):
        stripped = arguments.strip()
        if not stripped:
            return "{}"
        try:
            parsed = json.loads(stripped)
            return json.dumps(parsed, sort_keys=True, ensure_ascii=False, default=str)
        except json.JSONDecodeError:
            return stripped
    if isinstance(arguments, dict):
        return json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)
    if arguments is None:
        return "{}"
    return json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)


def _is_tool_message(msg: Any) -> bool:
    if isinstance(msg, dict):
        return msg.get("role") == "tool"
    return getattr(msg, "type", "") == "tool"


def _message_role(msg: Any) -> str:
    if isinstance(msg, dict):
        return str(msg.get("role", "unknown"))
    return str(getattr(msg, "type", "unknown"))


def _message_content(msg: Any) -> str:
    if isinstance(msg, dict):
        raw = msg.get("content", "")
    else:
        raw = getattr(msg, "content", "")
    if isinstance(raw, list):
        parts: list[str] = []
        for item in raw:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            else:
                parts.append(str(item))
        return " ".join(parts)
    return str(raw or "")


def _tool_call_id(msg: Any) -> str:
    if isinstance(msg, dict):
        return str(msg.get("tool_call_id") or "")
    return str(getattr(msg, "tool_call_id", "") or "")


def _assistant_tool_calls(msg: Any) -> list[Any]:
    if isinstance(msg, dict):
        if msg.get("role") != "assistant":
            return []
        calls = msg.get("tool_calls")
        return list(calls) if isinstance(calls, list) else []
    if getattr(msg, "type", "") != "ai":
        return []
    calls = getattr(msg, "tool_calls", None)
    return list(calls) if isinstance(calls, list) else []


def _call_id(tc: Any) -> str:
    if isinstance(tc, dict):
        return str(tc.get("id") or "")
    return str(getattr(tc, "id", "") or "")


def _without_tool_calls(msg: Any) -> Any:
    if isinstance(msg, dict):
        return {k: v for k, v in msg.items() if k != "tool_calls"}
    return msg


def _with_tool_calls(msg: Any, calls: list[Any]) -> Any:
    if isinstance(msg, dict):
        return {**msg, "tool_calls": calls}
    return msg


def _sanitize_tool_pairs(messages: list[Any]) -> list[Any]:
    """Drop orphaned tool results and unpaired assistant tool_calls."""
    out: list[Any] = []
    i = 0
    n = len(messages)
    while i < n:
        msg = messages[i]
        if _is_tool_message(msg):
            i += 1
            continue
        calls = _assistant_tool_calls(msg)
        if not calls:
            out.append(msg)
            i += 1
            continue

        j = i + 1
        tool_run: list[Any] = []
        while j < n and _is_tool_message(messages[j]):
            tool_run.append(messages[j])
            j += 1

        call_ids = [_call_id(tc) for tc in calls]
        if all(call_ids):
            present_ids = {_tool_call_id(tm) for tm in tool_run}
            matched_calls = [tc for tc in calls if _call_id(tc) in present_ids]
            matched_ids = {_call_id(tc) for tc in matched_calls}
            matched_tools = [tm for tm in tool_run if _tool_call_id(tm) in matched_ids]
        elif tool_run:
            matched_calls = calls
            matched_tools = tool_run
        else:
            matched_calls = []
            matched_tools = []

        if matched_calls and matched_tools:
            if len(matched_calls) == len(calls):
                out.append(msg)
            else:
                out.append(_with_tool_calls(msg, matched_calls))
            out.extend(matched_tools)
        elif _message_content(msg).strip():
            out.append(_without_tool_calls(msg))
        i = j
    return out


def _summarize_message(msg: Any) -> str:
    role = _message_role(msg)
    snippet = " ".join(_message_content(msg).split())
    if len(snippet) > 180:
        snippet = snippet[:177] + "..."
    if role == "tool":
        name = (
            msg.get("name", "tool")
            if isinstance(msg, dict)
            else (getattr(msg, "name", None) or "tool")
        )
        return f"[tool:{name}] {snippet}"
    calls = _assistant_tool_calls(msg)
    if role == "assistant" and not snippet and calls:
        names = ", ".join(
            str(
                ((tc.get("function") or {}).get("name") if isinstance(tc, dict) else getattr(tc, "name", ""))
                or "tool"
            )
            for tc in calls
        )
        return f"[assistant] tool_calls: {names}"
    return f"[{role}] {snippet}"


_EVIDENCE = re.compile(
    r"(error|failed|failure|traceback|exception|permission denied|not found|"
    r"no such|exit|command|path|file|line|diff|patch|test)", re.IGNORECASE)


_PROTECTED_TOOLS = frozenset({"skills"})


def _save_pruned(cache_dir: Path | None, content: str) -> Path | None:
    if cache_dir is None:
        return None
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        path = cache_dir / f"{hashlib.sha256(content.encode('utf-8')).hexdigest()[:12]}.txt"
        if not path.exists():
            path.write_text(content, encoding="utf-8")
        return path
    except OSError:
        return None


def prune_tool_results(
    messages: list[Any],
    char_limit: int,
    *,
    cache_dir: Path | None = None,
) -> list[Any]:
    """Shrink old tool output to fit a mid-turn character budget.

    The head and tail stay, evidence lines (paths, commands, errors, exit codes)
    are kept verbatim, and when ``cache_dir`` is given the full original output
    is saved to disk with a path pointer so the agent can re-read it if needed.
    """
    if char_limit <= 0:
        return list(messages)
    total = sum(len(str(m.get("content") or "")) for m in messages
                if isinstance(m, dict))
    if total <= char_limit:
        return list(messages)
    excess = total - char_limit
    out: list[Any] = []
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") != "tool" or excess <= 0:
            out.append(msg)
            continue
        if str(msg.get("name") or "") in _PROTECTED_TOOLS:
            out.append(msg)
            continue
        content = str(msg.get("content") or "")
        if len(content) <= 1200:
            out.append(msg)
            continue
        saved = _save_pruned(cache_dir, content)
        pointer = f"; full output saved at {saved}" if saved is not None else ""
        lines = content.splitlines()
        evidence = [line for line in lines if _EVIDENCE.search(line)][:24]
        head, tail = content[:500], content[-500:]
        if evidence:
            middle = "\n".join(evidence)
            shrunk = (
                head + f"\n…[tool output pruned{pointer}; evidence kept]\n"
                + middle + "\n…[tail]\n" + tail
            )
        else:
            shrunk = head + f"\n…[tool output pruned{pointer}]…\n" + tail
        if len(shrunk) >= len(content):
            out.append(msg)
            continue
        excess -= len(content) - len(shrunk)
        out.append({**msg, "content": shrunk})
    return out


def compact_messages(
    messages: list[Any],
    pinned_invariants: list[str] | tuple[str, ...] = (),
    existing_summary: str = "",
    max_keep: int = 8,
    char_limit: int = _SUMMARY_CHAR_LIMIT,
) -> tuple[list[Any], str]:
    """Zero-LLM compaction keeping the recent tail without splitting tool pairs.

    Backs the cut index up before any ``ToolMessage`` so an assistant turn with
    ``tool_calls`` and its ``ToolMessage`` responses are never separated.
    """
    max_keep = max(max_keep, 0)
    if len(messages) <= max_keep:
        return _sanitize_tool_pairs(list(messages)), existing_summary

    cut = len(messages) - max_keep
    while 0 < cut < len(messages) and _is_tool_message(messages[cut]):
        cut -= 1

    dropped = messages[:cut]
    kept = _sanitize_tool_pairs(list(messages[cut:]))
    if not dropped:
        return kept, existing_summary

    invariant_set = {inv.strip() for inv in pinned_invariants if inv.strip()}
    dropped_lines = [_summarize_message(m) for m in dropped]
    parts: list[str] = []
    if existing_summary.strip():
        parts.extend(
            line
            for line in existing_summary.splitlines()
            if line.strip() and line.strip() not in invariant_set
        )
    parts.extend(
        line for line in dropped_lines if line and line.strip() not in invariant_set
    )
    combined = "\n".join(parts)
    if len(combined) > char_limit:
        kept_lines: list[str] = []
        budget = max(char_limit - 4, 1)
        total = 0
        for line in reversed(combined.splitlines()):
            needed = len(line) + (1 if kept_lines else 0)
            if total + needed > budget:
                break
            kept_lines.append(line)
            total += needed
        if kept_lines:
            kept_lines.reverse()
            combined = "...\n" + "\n".join(kept_lines)
        else:
            combined = "..." + combined[-max(char_limit - 3, 1) :]
    return kept, combined


def _detect_repeating_cycle(
    recent: list[tuple[str, str]],
    action: str,
    arguments: object = "",
) -> str:
    """Detect 1-step (3x consecutive) or 2..4-step repeating tool-call cycles."""
    canon = canonical_tool_args(arguments)
    norm_recent = [(name, canonical_tool_args(arg)) for name, arg in recent]
    current = (action, canon)
    if len(norm_recent) >= 3 and all(item == current for item in norm_recent[-3:]):
        return f"anti_loop:{action}({canon})"
    seq = [*norm_recent, current]
    for period in (2, 3, 4):
        if len(seq) >= period * 3:
            tail = seq[-period:]
            prev1 = seq[-period * 2 : -period]
            prev2 = seq[-period * 3 : -period * 2]
            if tail == prev1 == prev2:
                names = "->".join(name for name, _ in tail)
                return f"anti_loop_cycle:{names}"
    return ""


def build_handoff_summary(
    messages: list[Any],
    existing_summary: str = "",
    pinned_invariants: list[str] | tuple[str, ...] = (),
    char_limit: int = _HANDOFF_CHAR_LIMIT,
) -> str:
    """Build a compact handoff summary when rolling over to a new session epoch."""
    _, summary = compact_messages(
        messages,
        pinned_invariants=pinned_invariants,
        existing_summary=existing_summary,
        max_keep=2,
        char_limit=char_limit,
    )
    return summary


_COMPACTION_SYSTEM_PROMPT = (
    "Summarize this conversation into a concise handoff note for the next session epoch.\n"
    "Use these exact markdown sections:\n"
    "## Goal\n"
    "## Constraints\n"
    "## Progress\n"
    "## Key Decisions\n"
    f"Stay under {_HANDOFF_CHAR_LIMIT} characters. Preserve exact file paths, commands, "
    "error messages, and open items. Output only the summary."
)


def _format_compaction_transcript(messages: list[dict[str, Any]], existing_summary: str) -> str:
    lines: list[str] = []
    for msg in messages:
        role = _message_role(msg)
        if role == "system":
            continue
        snippet = " ".join(_message_content(msg).split())
        if len(snippet) > 500:
            snippet = snippet[:497] + "..."
        if role == "tool":
            name = str(msg.get("name") or "tool") if isinstance(msg, dict) else "tool"
            lines.append(f"[tool:{name}] {snippet}")
        elif role == "assistant" and not snippet and _assistant_tool_calls(msg):
            lines.append(_summarize_message(msg))
        elif snippet:
            lines.append(f"[{role}] {snippet}")

    transcript = "\n".join(lines)
    if len(transcript) > _COMPACTION_TRANSCRIPT_LIMIT:
        transcript = "...(earlier turns omitted)\n" + transcript[-_COMPACTION_TRANSCRIPT_LIMIT:]

    sections: list[str] = []
    if existing_summary.strip():
        sections.append(f"Existing summary:\n{existing_summary.strip()}")
    if transcript:
        sections.append(f"Conversation:\n{transcript}")
    return "\n\n".join(sections)


async def summarize_compaction(
    messages: list[dict[str, Any]],
    *,
    existing_summary: str,
    cfg: Any,
    stream_fn: Any = None,
) -> str:
    """Ask the active LLM for a structured handoff summary, bounded to 15s and 1800 chars."""
    user_payload = _format_compaction_transcript(messages, existing_summary)
    if not user_payload:
        return ""
    if stream_fn is None:
        from heare.reactive.agent.llm import stream_chat_events

        active_stream = stream_chat_events
    else:
        active_stream = stream_fn

    prompt_messages = [
        {"role": "system", "content": _COMPACTION_SYSTEM_PROMPT},
        {"role": "user", "content": user_payload},
    ]
    parts: list[str] = []
    async with asyncio.timeout(_COMPACTION_TIMEOUT_S):
        async for ev in active_stream(
            prompt_messages,
            cfg,
            tools=None,
            temperature=0.2,
            timeout=_COMPACTION_TIMEOUT_S,
        ):
            if ev.get("type") == "delta":
                parts.append(str(ev.get("text") or ""))
    summary = "".join(parts).strip()
    if len(summary) > _HANDOFF_CHAR_LIMIT:
        summary = summary[: _HANDOFF_CHAR_LIMIT - 3].rstrip() + "..."
    return summary


class NudgeTracker:
    """Session-scoped scheduler for short English turn-tail nudges.

    Enforces: at most 1 nudge per turn, cooldown >= 5 turns, max 2 per session,
    and automatic suppression on urgent voice replies, greetings, and background
    cycles. Never mutates the static ``SystemMessage``.
    """

    def __init__(
        self,
        *,
        cooldown: int = _NUDGE_COOLDOWN_TURNS,
        max_per_session: int = _NUDGE_MAX_PER_SESSION,
    ) -> None:
        self._cooldown = max(cooldown, 1)
        self._max_per_session = max(max_per_session, 0)
        self.turn_count = 0
        self.last_nudge_turn = -self._cooldown
        self.session_nudges = 0

    def note_tool_used(self, name: str) -> None:
        """Reset nudge cooldown when the model proactively uses memory/skills."""
        if name in ("memory", "skills"):
            self.last_nudge_turn = self.turn_count

    def maybe_nudge(
        self,
        user_text: str,
        *,
        has_memory_tool: bool = False,
        has_skills_tool: bool = False,
        is_urgent_voice: bool = False,
        is_background: bool = False,
    ) -> str:
        self.turn_count += 1
        if is_urgent_voice or is_background:
            return ""
        if self.session_nudges >= self._max_per_session:
            return ""
        if self.turn_count - self.last_nudge_turn < self._cooldown:
            return ""
        cleaned = (user_text or "").strip()
        if not cleaned or _GREETING_RE.match(cleaned) or len(cleaned.split()) <= 2:
            return ""
        if has_memory_tool and self.session_nudges == 0:
            self.last_nudge_turn = self.turn_count
            self.session_nudges += 1
            return (
                "[nudge]If the user shared a durable preference, goal, or open thread, "
                "consider saving it concisely with the memory tool.[/nudge]"
            )
        if has_skills_tool:
            self.last_nudge_turn = self.turn_count
            self.session_nudges += 1
            return (
                "[nudge]If this workflow is reusable, consider saving or reading a local "
                "procedural skill via the skills tool.[/nudge]"
            )
        return ""
