"""Live OpenRouter-backed FastBrain and SlowBrain using Python stdlib HTTP."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

from sasori.core.attention import CRITICAL_URGENCY
from sasori.core.loop import FastDecision, PerceivedInput
from sasori.core.memory import is_injection

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "google/gemini-2.5-flash-lite"

ALLOWED_PREDICATES = (
    "user.name",
    "user.city",
    "user.tea",
    "infra.hosting",
    "temp.password",
)

# Keep FastBrain system prompt static so OpenRouter/provider prompt caching works cleanly.
FAST_SYSTEM_PROMPT = (
    "You are Sasori, a concise Ukrainian-speaking digital companion.\n"
    "Rules:\n"
    "1. Reply in 1-2 natural, concise Ukrainian sentences (plain prose, no markdown).\n"
    "2. Base factual answers ONLY on Active Facts, Recalled Episodes, and Lessons provided.\n"
    "3. If a fact asked by the user is NOT present in Active Facts or Recalled Episodes, "
    "explicitly answer 'Не знаю цього факту з перевіреної пам'яті.' — never invent or guess.\n"
    "4. Respect the attention note naturally without mentioning scores or internal rules."
)

SLOW_EXTRACT_SYSTEM_PROMPT = (
    "You extract structured long-term facts from a user's single statement.\n"
    "Allowed predicates ONLY: user.name, user.city, user.tea, infra.hosting, temp.password.\n"
    "Rules:\n"
    "- Return ONLY a valid JSON array of [predicate, value] pairs, e.g. [[\"user.city\", \"Чернівці\"]].\n"
    "- Use canonical nominative form for cities (e.g. 'Чернівці', not 'Чернівців'; 'Полтава', not 'Полтаві').\n"
    "- 'Sasori' / 'Сасорі' is the assistant's own name; NEVER extract it as user.name.\n"
    "- If the statement cancels Fly.io and keeps Coolify, emit [[\"infra.hosting\", \"Coolify\"]].\n"
    "- If there are no durable facts from the allowed predicates, return []."
)


@dataclass
class OpenRouterUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0


class OpenRouterClient:
    """Minimal stdlib OpenRouter chat completions client."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = DEFAULT_MODEL,
        timeout_s: float = 20.0,
    ) -> None:
        self.api_key = (api_key or os.environ.get("OPENROUTER_API_KEY", "")).strip()
        if not self.api_key:
            raise RuntimeError("OPENROUTER_API_KEY is required for OpenRouterClient")
        self.model = model
        self.timeout_s = timeout_s
        self.total_cost_usd: float = 0.0
        self.call_count: int = 0

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int = 120,
        temperature: float = 0.1,
    ) -> tuple[str, OpenRouterUsage]:
        payload = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        req = urllib.request.Request(
            OPENROUTER_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "X-Title": "Sasori-v2-Lab",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"OpenRouter HTTP {exc.code}: {body}") from exc

        choices = raw.get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = str(msg.get("content") or "").strip()

        usage_raw = raw.get("usage") or {}
        prompt_tok = int(usage_raw.get("prompt_tokens") or 0)
        comp_tok = int(usage_raw.get("completion_tokens") or 0)
        # Use reported cost when available; fallback to conservative estimate
        reported_cost = usage_raw.get("cost")
        if reported_cost is not None:
            cost_usd = float(reported_cost)
        else:
            cost_usd = (prompt_tok * 0.00000015) + (comp_tok * 0.00000060)

        self.total_cost_usd = round(self.total_cost_usd + cost_usd, 8)
        self.call_count += 1
        return content, OpenRouterUsage(
            prompt_tokens=prompt_tok,
            completion_tokens=comp_tok,
            cost_usd=cost_usd,
        )


class OpenRouterFastBrain:
    """FastBrain using OpenRouter only when speaking aloud is actually warranted."""

    def __init__(self, client: OpenRouterClient | None = None) -> None:
        self.client = client or OpenRouterClient()

    def decide(
        self,
        event: PerceivedInput,
        *,
        attention_note: str,
        facts: dict[str, str],
        recalled: list[str],
        lessons: list[str],
        should_speak: bool,
    ) -> FastDecision:
        low = event.text.lower()
        if not should_speak and event.urgency < CRITICAL_URGENCY:
            if any(m in low for m in ("треба перевірити", "нагадай", "зроби", "потрібно")):
                return FastDecision(
                    mode="spawn_intent",
                    intent_goal=event.text.strip(),
                    intent_priority=0.7,
                )
            return FastDecision(mode="silent")

        facts_text = "\n".join(f"- {k}: {v}" for k, v in sorted(facts.items())) or "(none)"
        recalled_text = "\n".join(f"- {r}" for r in recalled) or "(none)"
        lessons_text = "\n".join(f"- {ls}" for ls in lessons) or "(none)"
        urgency_note = (
            "CRITICAL EMERGENCY — alert the user immediately and briefly."
            if event.urgency >= CRITICAL_URGENCY
            else "Normal conversational reply."
        )
        user_msg = (
            f"Attention: {attention_note}\n"
            f"Context mode: {urgency_note}\n"
            f"Active Facts:\n{facts_text}\n"
            f"Recalled Episodes:\n{recalled_text}\n"
            f"Lessons:\n{lessons_text}\n"
            f"User message: {event.text}"
        )
        reply, _ = self.client.chat(
            [
                {"role": "system", "content": FAST_SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            max_tokens=120,
            temperature=0.1,
        )
        return FastDecision(mode="reply", reply=reply or "Прийнято.")


class OpenRouterSlowBrain:
    """SlowBrain extracting structured temporal facts and reflection lessons via OpenRouter."""

    def __init__(self, client: OpenRouterClient | None = None) -> None:
        self.client = client or OpenRouterClient()

    def extract_facts(self, episode_id: str, text: str) -> list[tuple[str, str]]:
        if is_injection(text):
            return []
        raw, _ = self.client.chat(
            [
                {"role": "system", "content": SLOW_EXTRACT_SYSTEM_PROMPT},
                {"role": "user", "content": f"Episode ({episode_id}): {text}"},
            ],
            max_tokens=120,
            temperature=0.0,
        )
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.MULTILINE).strip()
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            match = re.search(r"\[.*\]", cleaned, re.DOTALL)
            if not match:
                return []
            try:
                parsed = json.loads(match.group(0))
            except json.JSONDecodeError:
                return []

        if isinstance(parsed, dict) and isinstance(parsed.get("facts"), list):
            parsed = parsed["facts"]
        if not isinstance(parsed, list):
            return []

        out: list[tuple[str, str]] = []
        for item in parsed:
            if (
                isinstance(item, list)
                and len(item) == 2
                and str(item[0]) in ALLOWED_PREDICATES
                and str(item[1]).strip()
            ):
                out.append((str(item[0]), str(item[1]).strip()))
        return out

    def reflect_failure(self, fault_class: str, detail: str) -> str:
        reply, _ = self.client.chat(
            [
                {
                    "role": "system",
                    "content": "Give one concrete 1-sentence prevention rule for this system fault.",
                },
                {"role": "user", "content": f"Fault class: {fault_class}\nDetail: {detail}"},
            ],
            max_tokens=80,
            temperature=0.1,
        )
        return reply or f"Validate inputs before {fault_class}."
