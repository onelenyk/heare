"""Live OpenRouter-backed FastBrain and SlowBrain using Python stdlib HTTP."""

from __future__ import annotations

import json
import os
import re
import time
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
PREDICATE_RE = re.compile(r"^[a-z][a-z0-9_]{1,24}\.[a-z][a-z0-9_.-]{1,32}$")

# Keep FastBrain system prompt static so OpenRouter/provider prompt caching works cleanly.
FAST_SYSTEM_PROMPT = (
    "You are Sasori, a concise Ukrainian-speaking digital companion.\n"
    "Rules:\n"
    "1. Reply in 1-2 natural, concise Ukrainian sentences (plain prose, no markdown).\n"
    "2. If Context mode starts with 'CRITICAL EMERGENCY', immediately warn the user and suggest "
    "one concrete action based on the User message; NEVER answer 'Не знаю цього факту з перевіреної пам'яті.' in an emergency.\n"
    "3. For normal conversations, base factual answers ONLY on Active Facts, Recalled Episodes, and Lessons provided. "
    "If Active Facts and Recalled Episodes conflict, Active Facts ALWAYS represent the latest verified truth and override Recalled Episodes.\n"
    "4. If the user asks a factual question in normal mode and the fact is NOT present in Active Facts or Recalled Episodes, "
    "explicitly answer 'Не знаю цього факту з перевіреної пам'яті.' — never invent or guess.\n"
    "5. Respect the attention note naturally without mentioning scores or internal rules."
)

SLOW_EXTRACT_SYSTEM_PROMPT = (
    "You extract ONLY durable, long-term structured facts from a user's statement.\n"
    "Allowed namespaces: user.* (name, city, tea), infra.* (hosting), temp.password, "
    "person.<name>, project.<name>.<attr> (e.g. project.atlas.hosting), pref.<topic>.\n"
    "STRICT EXCLUSIONS (return [] instead of extracting these):\n"
    "- Weather, current mood, complaints, focus status, greetings, questions.\n"
    "- Single-day tasks, errands, timings, cache warnings, disk alerts, or metadata/episode IDs.\n"
    "Rules:\n"
    "- Return ONLY a valid JSON array of [predicate, value] pairs, e.g. [[\"user.city\", \"Чернівці\"], [\"person.nazar\", \"Backend developer from Kyiv on Atlas\"]].\n"
    "- Use canonical nominative form for cities (e.g. 'Чернівці', not 'Чернівців'; 'Полтава', not 'Полтаві').\n"
    "- 'Sasori' / 'Сасорі' is the assistant's own name; NEVER extract it as user.name.\n"
    "- If the statement cancels Fly.io and keeps Coolify, emit [[\"infra.hosting\", \"Coolify\"]].\n"
    "- Reuse canonical predicates on updates (e.g. always 'project.atlas.hosting', never invent '.previous').\n"
    "- If there are no durable long-term facts, return []."
)

SLOW_EXTRACT_BATCH_SYSTEM_PROMPT = (
    "You extract ONLY durable, long-term structured facts from a JSON list of episodes.\n"
    "Allowed namespaces: user.* (name, city, tea), infra.* (hosting), temp.password, "
    "person.<name>, project.<name>.<attr> (e.g. project.atlas.hosting), pref.<topic>.\n"
    "STRICT EXCLUSIONS (NEVER extract these):\n"
    "- Weather, current mood, complaints, focus status, greetings, questions.\n"
    "- Single-day tasks, errands, timings, cache/disk alerts, or metadata/episode IDs.\n"
    "Rules:\n"
    "- Return ONLY a valid JSON array of [episode_id, predicate, value] triples using the exact input episode_id.\n"
    "- Use canonical nominative form for cities (e.g. 'Чернівці', not 'Чернівців'; 'Полтава', not 'Полтаві').\n"
    "- 'Sasori' / 'Сасорі' is the assistant's own name; NEVER extract it as user.name.\n"
    "- If an episode cancels Fly.io and keeps Coolify, emit [episode_id, \"infra.hosting\", \"Coolify\"].\n"
    "- Reuse canonical predicates on updates (e.g. always 'project.atlas.hosting', never invent '.previous').\n"
    "- If no durable long-term facts exist in the batch, return []."
)

SLOW_INTENT_SYSTEM_PROMPT = (
    "You plan ONE next concrete step for a synthetic autonomous goal in Sasori.\n"
    "Respond ONLY with a valid JSON object matching:\n"
    '{"action": "ask_user|run_puppet|reflect|note", "note": "short explanation", '
    '"next_status": "active|waiting|done", "question": "optional question if ask_user", '
    '"puppet": "optional filename from available puppets", "payload": {}, '
    '"fault_class": "optional class if reflect", "detail": "optional detail if reflect"}\n'
    "CRITICAL RULES:\n"
    "- If Active Facts OR Recalled Episodes already contain the answer to the goal, you MUST choose "
    "action=\"note\" and next_status=\"done\" summarizing what you found.\n"
    "- If required knowledge is missing from Active Facts AND Recalled Episodes (e.g. 'who is X' and X is unknown), "
    "you MUST choose action=\"ask_user\", provide a concrete question, and set next_status=\"waiting\".\n"
    "- NEVER choose action=\"reflect\" for knowledge/person/fact goals; reserve \"reflect\" ONLY for real system/tool faults.\n"
    "- Only choose action=\"run_puppet\" if an appropriate puppet filename exists in Available Puppets."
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
        self.last_trace: dict[str, object] | None = None

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int = 120,
        temperature: float = 0.1,
    ) -> tuple[str, OpenRouterUsage]:
        t0 = time.monotonic()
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
        raw: dict[str, object] = {}
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    raw = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")[:300]
                if exc.code in (429, 502, 503, 504) and attempt < 3:
                    time.sleep(1.5 * (attempt + 1))
                    continue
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
        self.last_trace = {
            "model": self.model,
            "messages": messages,
            "response": content,
            "prompt_tokens": prompt_tok,
            "completion_tokens": comp_tok,
            "cost_usd": cost_usd,
            "latency_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }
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
            if any(
                m in low
                for m in (
                    "треба перевірити",
                    "не забути",
                    "треба ",
                    "нагадай",
                    "зроби",
                    "потрібно",
                    "remember to",
                    "don't forget",
                    "todo",
                )
            ):
                return FastDecision(
                    mode="spawn_intent",
                    intent_goal=event.text.strip(),
                    intent_priority=0.72,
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

    def speak_proactive(
        self,
        *,
        item_summary: str,
        facts: dict[str, str],
        lessons: list[str],
        attention_note: str,
    ) -> str:
        facts_text = "\n".join(f"- {k}: {v}" for k, v in sorted(facts.items())) or "(none)"
        lessons_text = "\n".join(f"- {ls}" for ls in lessons) or "(none)"
        user_msg = (
            f"Attention: {attention_note}\n"
            "Context mode: PROACTIVE OUTREACH — the user is now free; briefly and tactfully bring up "
            "this pending item in 1 concise Ukrainian sentence.\n"
            f"Active Facts:\n{facts_text}\n"
            f"Lessons:\n{lessons_text}\n"
            f"Pending item: {item_summary}"
        )
        reply, _ = self.client.chat(
            [
                {"role": "system", "content": FAST_SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            max_tokens=100,
            temperature=0.2,
        )
        return reply or f"До речі: {item_summary}"


def _is_clean_durable_predicate(pred: str) -> bool:
    if not PREDICATE_RE.match(pred):
        return False
    if pred.endswith((".episode", ".weather", ".previous")):
        return False
    if pred.startswith("task.") or (pred.startswith("temp.") and pred != "temp.password"):
        return False
    return pred not in ("user.status", "user.weather")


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
                {"role": "user", "content": f"Text: {text}"},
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
            if isinstance(item, list) and len(item) == 2:
                pred = str(item[0]).strip().lower()
                val = str(item[1]).strip()
                if _is_clean_durable_predicate(pred) and val:
                    out.append((pred, val))
        return out

    def extract_facts_batch(self, episodes: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
        trusted_eps = [(eid, txt) for eid, txt in episodes if not is_injection(txt)]
        if not trusted_eps:
            return []
        valid_ids = {eid for eid, _ in trusted_eps}
        payload = [{"episode_id": eid, "text": txt} for eid, txt in trusted_eps]
        raw, _ = self.client.chat(
            [
                {"role": "system", "content": SLOW_EXTRACT_BATCH_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            max_tokens=320,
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

        out: list[tuple[str, str, str]] = []
        for item in parsed:
            if isinstance(item, list) and len(item) == 3:
                eid = str(item[0]).strip()
                pred = str(item[1]).strip().lower()
                val = str(item[2]).strip()
                if eid in valid_ids and _is_clean_durable_predicate(pred) and val:
                    out.append((eid, pred, val))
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

    def plan_intent_step(
        self,
        goal: str,
        why: str,
        *,
        steps_taken: list[dict[str, object]],
        active_facts: dict[str, str],
        recalled: list[str],
        puppets: list[str],
    ) -> dict[str, object]:
        user_msg = json.dumps(
            {
                "goal": goal,
                "why": why,
                "steps_taken": steps_taken[-6:],
                "active_facts": active_facts,
                "recalled_episodes": recalled,
                "available_puppets": puppets,
            },
            ensure_ascii=False,
        )
        raw, _ = self.client.chat(
            [
                {"role": "system", "content": SLOW_INTENT_SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            max_tokens=220,
            temperature=0.1,
        )
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.MULTILINE).strip()
        parsed: object = None
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", cleaned, re.DOTALL)
            if match:
                try:
                    parsed = json.loads(match.group(0))
                except json.JSONDecodeError:
                    parsed = None

        if not isinstance(parsed, dict):
            return {
                "action": "ask_user",
                "question": f"Need clarification or missing information for goal: {goal}",
                "note": "Could not parse planner JSON; requesting user clarification.",
                "next_status": "waiting",
            }

        action = str(parsed.get("action") or "note")
        if action not in ("ask_user", "run_puppet", "reflect", "note"):
            action = "note"
        next_status = str(parsed.get("next_status") or "active")
        if next_status not in ("active", "waiting", "done"):
            next_status = "active"
        out: dict[str, object] = {
            "action": action,
            "note": str(parsed.get("note") or f"Planned step ({action}) for {goal}."),
            "next_status": next_status,
        }
        if parsed.get("question"):
            out["question"] = str(parsed["question"])
        if parsed.get("puppet"):
            out["puppet"] = str(parsed["puppet"])
        if isinstance(parsed.get("payload"), dict):
            out["payload"] = dict(parsed["payload"])
        if parsed.get("fault_class"):
            out["fault_class"] = str(parsed["fault_class"])
        if parsed.get("detail"):
            out["detail"] = str(parsed["detail"])
        return out
