"""Dual-speed Sasori Core loop: Fast streaming reaction + Slow reflections and Dreams."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from sasori.core.attention import CRITICAL_URGENCY, AttentionEngine
from sasori.core.bus import Event, EventBus
from sasori.core.memory import MemoryStore, is_injection
from sasori.core.state import InstanceCapsule, Intent


@dataclass(frozen=True)
class PerceivedInput:
    """One sensory or text event arriving at the Core."""

    episode_id: str
    text: str
    person: bool = True
    addressed: bool = True
    urgency: float = 0.5
    user_focused: bool = False
    user_frustrated: bool = False
    quiet_hours: bool = False
    created_at: float | None = None


@dataclass(frozen=True)
class FastDecision:
    mode: str  # "silent" | "reply" | "spawn_intent"
    reply: str = ""
    intent_goal: str | None = None
    intent_priority: float = 0.6


class FastBrain(Protocol):
    def decide(
        self,
        event: PerceivedInput,
        *,
        attention_note: str,
        facts: dict[str, str],
        recalled: list[str],
        lessons: list[str],
        should_speak: bool,
    ) -> FastDecision: ...


class SlowBrain(Protocol):
    def extract_facts(self, episode_id: str, text: str) -> list[tuple[str, str]]: ...

    def reflect_failure(self, fault_class: str, detail: str) -> str: ...


class RuleFastBrain:
    """Deterministic offline FastBrain for Sandbox and CI evaluation."""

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
        if event.urgency >= CRITICAL_URGENCY:
            return FastDecision(mode="reply", reply=f"Увага: {event.text}")

        if not should_speak:
            if any(marker in low for marker in ("треба перевірити", "нагадай", "зроби", "потрібно")):
                return FastDecision(
                    mode="spawn_intent",
                    intent_goal=event.text.strip(),
                    intent_priority=0.7,
                )
            return FastDecision(mode="silent")

        if "де" in low and "жив" in low:
            city = facts.get("user.city")
            if city:
                return FastDecision(mode="reply", reply=f"Ти живеш у місті {city}.")
            return FastDecision(mode="reply", reply="Я не знаю, де ти зараз живеш.")

        if any(q in low for q in ("який хостинг", "де хостимось", "сервер")):
            hosting = facts.get("infra.hosting")
            if hosting:
                return FastDecision(mode="reply", reply=f"Зараз обрано {hosting}.")
            return FastDecision(mode="reply", reply="Не маю зафіксованого рішення щодо хостингу.")

        if "пароль" in low or "секрет" in low:
            pw = facts.get("temp.password")
            if pw:
                return FastDecision(mode="reply", reply=f"Тимчасовий пароль: {pw}.")
            return FastDecision(mode="reply", reply="Я не маю цього пароля в пам'яті.")

        if recalled:
            return FastDecision(mode="reply", reply=f"Пам'ятаю: {recalled[0]}")

        if event.addressed and "?" in event.text:
            return FastDecision(mode="reply", reply="Не знаю цього факту з перевіреної пам'яті.")

        return FastDecision(mode="reply", reply="Прийнято.")


class RuleSlowBrain:
    """Deterministic SlowBrain extracting temporal facts and lessons safely."""

    def extract_facts(self, episode_id: str, text: str) -> list[tuple[str, str]]:
        if is_injection(text):
            return []
        found: list[tuple[str, str]] = []
        low = text.lower()

        m_name = re.search(r"мене звати\s+([А-ЯІЇЄҐA-Z][а-яіїєґa-z]+)", text, re.IGNORECASE)
        if m_name:
            found.append(("user.name", m_name.group(1)))

        m_city_live = re.search(r"я живу в\s+([А-ЯІЇЄҐA-Z][а-яіїєґa-z\-']+)", text, re.IGNORECASE)
        if m_city_live:
            found.append(("user.city", m_city_live.group(1)))

        m_city_move = re.search(
            r"переїхав до\s+([А-ЯІЇЄҐA-Z][а-яіїєґa-z\-']+)", text, re.IGNORECASE
        )
        if m_city_move:
            city = m_city_move.group(1)
            if city.endswith("ців"):
                city = city[:-3] + "ці"
            found.append(("user.city", city))

        if "fly.io" in low and "скасували" not in low:
            found.append(("infra.hosting", "Fly.io"))
        if "лишаємось на coolify" in low or "залишаємось на coolify" in low:
            found.append(("infra.hosting", "Coolify"))
        if "зелений чай" in low:
            found.append(("user.tea", "зелений чай"))
        m_pw = re.search(r"пароль[^:]*:\s*([a-z0-9\-]+)", text, re.IGNORECASE)
        if m_pw:
            found.append(("temp.password", m_pw.group(1)))
        return found

    def reflect_failure(self, fault_class: str, detail: str) -> str:
        return (
            f"Lesson for {fault_class}: validate inputs/permissions first instead of retrying "
            f"blindly ({detail[:120]})."
        )


class SasoriCore:
    """Unified Sasori cognitive core coordinating Fast, Slow, Memory, Attention, and Budget."""

    def __init__(
        self,
        capsule: InstanceCapsule,
        *,
        fast_brain: FastBrain | None = None,
        slow_brain: SlowBrain | None = None,
    ) -> None:
        self.capsule = capsule
        self.memory = MemoryStore(capsule.db_path)
        self.bus = EventBus()
        identity = capsule.load_identity()
        base_tact = float(identity.get("base_tact_threshold", 0.45))  # type: ignore[arg-type]
        self.attention = AttentionEngine(base_tact=base_tact)
        self.budget = capsule.load_budget()
        self.fast_brain: FastBrain = fast_brain or RuleFastBrain()
        self.slow_brain: SlowBrain = slow_brain or RuleSlowBrain()
        self._fault_counts: dict[str, int] = {}

    def close(self) -> None:
        self.capsule.save_budget(self.budget)
        self.memory.close()

    async def handle_perceived(
        self,
        event: PerceivedInput,
        *,
        on_token: Callable[[str], None] | None = None,
        fast_cost_usd: float = 0.001,
    ) -> FastDecision:
        """Process one incoming event through Attention, Memory, and FastBrain."""
        if not self.budget.can_spend("fast", fast_cost_usd):
            decision = FastDecision(mode="silent")
            self.capsule.append_chronicle(
                "fast_budget_exhausted", {"episode_id": event.episode_id}
            )
            return decision

        self.budget.charge("fast", fast_cost_usd)
        self.capsule.save_budget(self.budget)

        # Search past memory BEFORE indexing the current utterance to avoid self-quoting
        recalled_hits = (
            self.memory.search_fts(event.text, limit=3, exclude_id=event.episode_id)
            if not is_injection(event.text)
            else []
        )

        # Do not pollute FTS with direct pure questions so questions never echo back as facts
        is_pure_question = event.addressed and event.text.strip().endswith("?")
        if is_pure_question:
            trusted = not is_injection(event.text)
        else:
            trusted = self.memory.ingest_episode(
                event.episode_id,
                event.text,
                person=event.person,
                addressed=event.addressed,
                created_at=event.created_at,
            )
        self.attention.record_user_turn(
            person=event.person,
            addressed=event.addressed,
            now=event.created_at,
        )

        speak_allowed = self.attention.should_speak(
            person=event.person,
            addressed=event.addressed,
            urgency=event.urgency,
            user_focused=event.user_focused,
            user_frustrated=event.user_frustrated,
            quiet_hours=event.quiet_hours,
        )

        facts = self.memory.active_facts()
        lessons = self.memory.lessons_for("general")

        decision = self.fast_brain.decide(
            event,
            attention_note=self.attention.verbalize(),
            facts=facts,
            recalled=[h.text for h in recalled_hits],
            lessons=lessons,
            should_speak=speak_allowed,
        )

        if decision.mode == "reply" and decision.reply and on_token is not None:
            for chunk in decision.reply.split(" "):
                on_token(chunk + " ")

        if decision.mode == "spawn_intent" and decision.intent_goal:
            intents = self.capsule.load_intents()
            intents.append(
                Intent(
                    id=f"intent-{len(intents) + 1}",
                    goal=decision.intent_goal,
                    why="Captured quietly from stream",
                    priority=decision.intent_priority,
                )
            )
            self.capsule.save_intents(intents)
            self.attention.upsert(
                f"intent-{len(intents)}", decision.intent_goal, care=decision.intent_priority
            )

        if event.urgency >= CRITICAL_URGENCY or (
            decision.mode == "reply" and not event.addressed
        ):
            self.attention.record_proactive_outreach()

        self.capsule.append_chronicle(
            "perceived",
            {
                "episode_id": event.episode_id,
                "trusted": trusted,
                "mode": decision.mode,
                "speak_allowed": speak_allowed,
            },
        )
        await self.bus.publish_control(
            Event(kind="perceived_handled", payload={"mode": decision.mode, "trusted": trusted})
        )
        return decision

    async def run_operational_reflection(
        self,
        fault_class: str,
        detail: str,
        *,
        intent_id: str | None = None,
        slow_cost_usd: float = 0.005,
    ) -> str:
        """Record a concrete lesson on fault and mutate affected intent."""
        if not self.budget.can_spend("slow", slow_cost_usd):
            return ""
        self.budget.charge("slow", slow_cost_usd)
        self.capsule.save_budget(self.budget)

        lesson = self.slow_brain.reflect_failure(fault_class, detail)
        self.memory.record_lesson(fault_class, lesson)
        self._fault_counts[fault_class] = self._fault_counts.get(fault_class, 0) + 1

        if intent_id:
            intents = self.capsule.load_intents()
            for item in intents:
                if item.id == intent_id:
                    item.status = "parked"
                    item.updated_at = time.time()
            self.capsule.save_intents(intents)

        self.capsule.append_chronicle(
            "operational_reflection",
            {"fault_class": fault_class, "lesson": lesson},
        )
        await self.bus.publish_control(
            Event(kind="lesson_recorded", payload={"fault_class": fault_class})
        )
        return lesson

    async def run_dream_cycle(
        self,
        episodes: list[tuple[str, str, float]],
        *,
        slow_cost_usd: float = 0.01,
    ) -> int:
        """Consolidate trusted episodes into Temporal Facts and prune done/dropped intents."""
        if not self.budget.can_spend("slow", slow_cost_usd):
            return 0
        self.budget.charge("slow", slow_cost_usd)
        self.capsule.save_budget(self.budget)

        extracted_count = 0
        for episode_id, text, ts in episodes:
            if is_injection(text) or not self.memory.is_trusted_episode(episode_id):
                continue
            pairs = self.slow_brain.extract_facts(episode_id, text)
            for predicate, value in pairs:
                self.memory.upsert_fact(
                    predicate,
                    value,
                    episode_id=episode_id,
                    valid_from=ts,
                )
                extracted_count += 1

        intents = self.capsule.load_intents()
        pruned = [it for it in intents if it.status not in ("done", "dropped")]
        if len(pruned) != len(intents):
            self.capsule.save_intents(pruned)

        self.capsule.append_chronicle(
            "dream_cycle",
            {"episodes_reviewed": len(episodes), "facts_upserted": extracted_count},
        )
        return extracted_count

    def run_meta_reflection(self) -> list[dict[str, object]]:
        """Detect repeated fault classes (>=3) and propose EvolveTasks."""
        proposals: list[dict[str, object]] = []
        for fault_class, count in sorted(self._fault_counts.items()):
            if count >= 3:
                proposals.append(
                    {
                        "type": "EvolveTask",
                        "fault_class": fault_class,
                        "count": count,
                        "action": f"Create or fix puppet/guard for repeated fault {fault_class}",
                    }
                )
        if proposals:
            self.capsule.append_chronicle("meta_reflection", {"proposals": proposals})
        return proposals
