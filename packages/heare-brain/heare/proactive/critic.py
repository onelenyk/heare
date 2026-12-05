"""Isolated Phase-2 Critic / Advisor evaluator for ``heare.proactive``.

Evaluates pending triggers and returns a ``LoopVerdictSchema`` with
First-Token Commitment (``verdict: "SILENT" | "SIGNAL"``).

Extension points for future agents:
- Register deterministic 0-token risk checks via ``Critic.add_rule(fn)``;
  any rule returning a non-empty string immediately emits a ``risk`` SIGNAL
  without spending model tokens.
- Supply an async ``llm_call(system_prompt, user_prompt) -> str`` (e.g.
  backed by ``Chat.reply(..., is_background=True)``) for nuanced judgment.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from heare.proactive.gate import LoopVerdictSchema

logger = logging.getLogger("heare.proactive.critic")

DeterministicRule = Callable[[Sequence[Any]], str | None]
LLMRunner = Callable[[str, str], Awaitable[str]]
StructuredRunner = Callable[[str, str, type[LoopVerdictSchema]], Awaitable[LoopVerdictSchema]]

_CRITIC_SYSTEM_PROMPT = (
    "You are a strict heartbeat gate and silent advisor. "
    "Default to SILENT unless an item is genuinely timely, actionable, and worth interrupting."
)


@dataclass
class Critic:
    """Two-tier Phase-2 evaluator: deterministic risk rules first, LLM second."""

    llm_call: LLMRunner | None = None
    structured_call: StructuredRunner | None = None
    rules: list[DeterministicRule] = field(default_factory=list)

    def add_rule(self, rule: DeterministicRule) -> None:
        """Register a zero-token deterministic risk check."""
        self.rules.append(rule)

    async def evaluate(self, items: Sequence[Any]) -> LoopVerdictSchema:
        """Return ``LoopVerdictSchema`` for pending heartbeat items."""
        if not items:
            return LoopVerdictSchema(verdict="SILENT", text="")

        for rule in self.rules:
            try:
                risk_text = rule(items)
            except Exception:
                logger.exception("deterministic critic rule failed; skipping")
                continue
            if risk_text and risk_text.strip():
                return LoopVerdictSchema(
                    verdict="SIGNAL",
                    kind="risk",
                    text=risk_text.strip(),
                )

        if self.structured_call is None and self.llm_call is None:
            return LoopVerdictSchema(verdict="SILENT", text="")

        summary = "; ".join(
            f"[{getattr(i, 'why', 'trigger')}] {getattr(i, 'what', i)}"
            for i in items
        )
        if self.structured_call is not None:
            prompt = (
                "Decide whether to interrupt the owner right now or stay SILENT.\n"
                f"Pending triggers: {summary}"
            )
            try:
                return await self.structured_call(_CRITIC_SYSTEM_PROMPT, prompt, LoopVerdictSchema)
            except Exception:
                logger.exception("phase-2 structured critic failed; defaulting to SILENT")
                return LoopVerdictSchema(verdict="SILENT", text="")

        prompt = (
            "Decide whether to interrupt the owner right now or stay SILENT.\n"
            'Return JSON only: {"verdict": "SILENT" | "SIGNAL", '
            '"kind": "context" | "urge" | "risk", "text": "..."}.\n'
            f"Pending triggers: {summary}"
        )
        try:
            assert self.llm_call is not None
            raw = (await self.llm_call(_CRITIC_SYSTEM_PROMPT, prompt)).strip()
            start, end = raw.find("{"), raw.rfind("}")
            if start != -1 and end > start:
                data = json.loads(raw[start : end + 1])
                return LoopVerdictSchema.model_validate(data)
        except Exception:
            logger.exception("phase-2 critic evaluation failed; defaulting to SILENT")
        return LoopVerdictSchema(verdict="SILENT", text="")
