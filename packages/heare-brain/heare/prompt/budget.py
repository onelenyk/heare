"""How much of the conversation the model sees: the assembly's budget.

The core counts messages; a model counts tokens. This is a policy, not a
law of conversation, so it lives in the brain: the pinned system prompt is
kept whole, and the oldest turns go first. Four characters per token is an
estimate until a real tokenizer is measured.
"""

from __future__ import annotations

import json
import logging
from math import ceil

CHARS_PER_TOKEN = 4
NON_ASCII_CHARS_PER_TOKEN = 2
DEFAULT_TOKENS = 6000

logger = logging.getLogger("heare.prompt.budget")


def _tokens(text: str) -> int:
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    return ceil(ascii_chars / CHARS_PER_TOKEN + non_ascii / NON_ASCII_CHARS_PER_TOKEN)


def _message_tokens(msg: dict) -> int:
    total = _tokens(str(msg.get("content", "") or ""))
    tool_calls = msg.get("tool_calls")
    if tool_calls:
        total += _tokens(json.dumps(tool_calls, ensure_ascii=False, default=str))
    return total


def fit(
    system: str, turns: list[dict], *, limit: int = DEFAULT_TOKENS
) -> tuple[str, list[dict]]:
    """Trim the oldest turns until the prompt fits the budget.

    The system prompt is pinned — laws and profile included — so it is
    never cut here, even when it alone is over. One turn is dropped with
    its pair, keeping user/assistant order intact, and the last two turns
    stay whatever the estimate says: an empty conversation is worse than a
    long one.
    """
    used = _tokens(system)
    if used >= limit:
        logger.warning(
            "system prompt alone is %d tokens, over the %d budget — kept whole",
            used, limit,
        )
    kept = list(turns)
    while len(kept) > 2 and used + sum(_message_tokens(m) for m in kept) > limit:
        kept = kept[2:]
    return system, kept
