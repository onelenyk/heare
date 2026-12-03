"""Time-Traveling Stream Rules (TTSR) for ``heare.model``.

Inspired by ``oh-my-pi``: lightweight, extensible pattern guardrails that
inspect streamed text chunks in real time. When a rule triggers, ``Chat.reply``
can interrupt the current stream and retry once with an inline correction
before the broken output reaches ``heare-voice`` or ``Core``.

Kept free of ``langchain`` / ``langgraph`` imports so module import stays
instant and ``tests/heare/test_dependencies.py`` boundaries remain intact.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class StreamRule:
    """Single real-time stream guardrail."""

    id: str
    pattern: re.Pattern[str]
    correction: str
    channels: frozenset[str] = frozenset()  # empty = applies to all channels


DEFAULT_RULES: tuple[StreamRule, ...] = (
    StreamRule(
        id="no_leaked_tool_markup",
        pattern=re.compile(r"</?(?:function_calls|invoke|tool_call|antml:[a-z_]+)\b", re.I),
        correction=(
            "Never emit raw XML tool-call tags in text output. "
            "Use declared tool calls or answer in plain natural language."
        ),
    ),
    StreamRule(
        id="no_voice_markdown_lists",
        pattern=re.compile(r"(?:^|\n)\s*(?:#{1,6}\s+|[-*•]\s+|\d+\.\s+)", re.M),
        correction=(
            "This is a voice reply: do not use Markdown headings, bullet points, "
            "or numbered lists. Speak in 1-3 short, natural sentences."
        ),
        channels=frozenset({"voice"}),
    ),
)


@dataclass
class StreamGuard:
    """Stateful per-attempt scanner over streamed text chunks."""

    rules: tuple[StreamRule, ...] = DEFAULT_RULES
    channel: str = ""
    _buffer: str = field(default="", init=False)
    _triggered: set[str] = field(default_factory=set, init=False)

    def active_rules(self) -> tuple[StreamRule, ...]:
        ch = (self.channel or "").strip().lower()
        return tuple(
            r for r in self.rules if not r.channels or ch in r.channels
        )

    def check(self, chunk: str) -> StreamRule | None:
        """Append ``chunk`` and return the first newly-violated rule, if any."""
        if not chunk:
            return None
        self._buffer += chunk
        # Keep a sliding window large enough for multi-line patterns without unbounded growth.
        if len(self._buffer) > 4096:
            self._buffer = self._buffer[-2048:]
        for rule in self.active_rules():
            if rule.id in self._triggered:
                continue
            if rule.pattern.search(self._buffer):
                self._triggered.add(rule.id)
                return rule
        return None
