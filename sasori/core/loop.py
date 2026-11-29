"""Dual-speed Sasori Core loop: Fast streaming reaction + Slow reflections and Dreams."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from sasori.core.attention import CRITICAL_URGENCY, HABIT_WEIGHTS, AttentionEngine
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

    def speak_proactive(
        self,
        *,
        item_summary: str,
        facts: dict[str, str],
        lessons: list[str],
        attention_note: str,
    ) -> str: ...


class SlowBrain(Protocol):
    def extract_facts(self, episode_id: str, text: str) -> list[tuple[str, str]]: ...

    def extract_facts_batch(
        self, episodes: list[tuple[str, str]]
    ) -> list[tuple[str, str, str]]: ...

    def reflect_failure(self, fault_class: str, detail: str) -> str: ...

    def plan_intent_step(
        self,
        goal: str,
        why: str,
        *,
        steps_taken: list[dict[str, object]],
        active_facts: dict[str, str],
        recalled: list[str],
        puppets: list[str],
    ) -> dict[str, object]: ...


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
            if any(
                marker in low
                for marker in (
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

    def speak_proactive(
        self,
        *,
        item_summary: str,
        facts: dict[str, str],
        lessons: list[str],
        attention_note: str,
    ) -> str:
        return f"До речі: {item_summary}"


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

    def extract_facts_batch(self, episodes: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
        out: list[tuple[str, str, str]] = []
        for episode_id, text in episodes:
            for pred, val in self.extract_facts(episode_id, text):
                out.append((episode_id, pred, val))
        return out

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
        goal_low = goal.lower()
        if any(tok in goal_low for tok in ("puppets", "навич", "skill")) and puppets:
            return {
                "action": "run_puppet",
                "puppet": puppets[0],
                "payload": {"numbers": [2, 4, 6]},
                "note": f"Tested puppet {puppets[0]} in subprocess.",
                "next_status": "done",
            }
        if any(tok in goal_low for tok in ("стійк", "збо", "resilien", "fault")):
            return {
                "action": "reflect",
                "fault_class": "sandbox_goal_probe",
                "detail": goal,
                "note": "Ran operational fault reflection.",
                "next_status": "done",
            }
        if any(tok in goal_low for tok in ("пам'ят", "memory", "профіл", "audit")):
            return {
                "action": "note",
                "note": f"Audited active memory ({len(active_facts)} facts).",
                "next_status": "done",
            }
        if recalled:
            return {
                "action": "note",
                "note": f"Found in memory: {recalled[0]}",
                "next_status": "done",
            }
        return {
            "action": "ask_user",
            "question": f"I have no info yet for goal: {goal}. Could you tell me?",
            "note": "Missing information in memory — waiting for user input.",
            "next_status": "waiting",
        }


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
        self.last_trace: dict[str, object] | None = None

    def close(self) -> None:
        self.capsule.save_budget(self.budget)
        self.memory.close()

    async def handle_perceived(
        self,
        event: PerceivedInput,
        *,
        on_token: Callable[[str], None] | None = None,
        fast_cost_usd: float | None = None,
    ) -> FastDecision:
        """Process one incoming event through Attention, Memory, and FastBrain."""
        unanswered_before = self.attention.unanswered_outreaches
        injection_flag = is_injection(event.text)
        is_pure_question = event.addressed and event.text.strip().endswith("?")

        # Search past memory BEFORE indexing the current utterance to avoid self-quoting
        recalled_hits = (
            self.memory.search_fts(event.text, limit=3, exclude_id=event.episode_id)
            if not injection_flag
            else []
        )

        # Do not pollute FTS with direct pure questions so questions never echo back as facts
        if is_pure_question:
            trusted = not injection_flag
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

        unanswered_at_gate = self.attention.unanswered_outreaches
        habit_weight = HABIT_WEIGHTS[min(unanswered_at_gate, len(HABIT_WEIGHTS) - 1)]
        effective_urgency = round(event.urgency * habit_weight, 4)
        threshold = self.attention.tact_threshold(
            user_focused=event.user_focused,
            user_frustrated=event.user_frustrated,
            quiet_hours=event.quiet_hours,
        )
        if event.urgency >= CRITICAL_URGENCY:
            gate_reason = f"urgency >= CRITICAL_URGENCY ({CRITICAL_URGENCY})"
        elif not event.person:
            gate_reason = "person == False (self-echo guard)"
        elif event.addressed:
            gate_reason = "addressed == True"
        elif event.user_focused or event.quiet_hours:
            gate_reason = "suppressed by user_focused or quiet_hours"
        elif effective_urgency > threshold:
            gate_reason = "effective_urgency > tact_threshold"
        else:
            gate_reason = "effective_urgency <= tact_threshold"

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
        attention_note = self.attention.verbalize()

        # Silent turns cost $0 and never get blocked by fast USD caps; check fast budget only before speaking.
        if (speak_allowed or event.urgency >= CRITICAL_URGENCY) and (
            self.budget.remaining("fast") <= 0.0
            or (fast_cost_usd is not None and not self.budget.can_spend("fast", fast_cost_usd))
        ):
            decision = FastDecision(mode="silent")
            self.last_trace = {
                "episode_id": event.episode_id,
                "input": {
                    "text": event.text,
                    "person": event.person,
                    "addressed": event.addressed,
                    "urgency": event.urgency,
                    "user_focused": event.user_focused,
                    "user_frustrated": event.user_frustrated,
                    "quiet_hours": event.quiet_hours,
                    "created_at": event.created_at,
                },
                "injection_detected": injection_flag,
                "is_pure_question": is_pure_question,
                "trusted": trusted,
                "attention_gate": {
                    "base_tact": self.attention.base_tact,
                    "unanswered_before": unanswered_before,
                    "unanswered_at_gate": unanswered_at_gate,
                    "habit_weight": habit_weight,
                    "effective_urgency": effective_urgency,
                    "tact_threshold": threshold,
                    "critical_urgency_cutoff": CRITICAL_URGENCY,
                    "speak_allowed": False,
                    "gate_reason": "fast_budget_exhausted",
                    "attention_note": attention_note,
                },
                "memory_lookup": {
                    "active_facts": facts,
                    "recalled_hits": [
                        {"id": h.id, "text": h.text, "created_at": h.created_at}
                        for h in recalled_hits
                    ],
                    "lessons": lessons,
                },
                "decision": {
                    "mode": decision.mode,
                    "reply": decision.reply,
                    "intent_goal": decision.intent_goal,
                    "intent_priority": decision.intent_priority,
                },
                "llm_called": False,
                "llm_trace": None,
            }
            self.capsule.append_chronicle(
                "fast_budget_exhausted", {"episode_id": event.episode_id}
            )
            return decision

        client_obj = getattr(self.fast_brain, "client", None)
        if client_obj is not None and hasattr(client_obj, "last_trace"):
            client_obj.last_trace = None

        decision = self.fast_brain.decide(
            event,
            attention_note=attention_note,
            facts=facts,
            recalled=[h.text for h in recalled_hits],
            lessons=lessons,
            should_speak=speak_allowed,
        )

        llm_trace = getattr(client_obj, "last_trace", None)
        charged_usd = 0.0
        if isinstance(llm_trace, dict):
            actual_cost = max(0.0, float(llm_trace.get("cost_usd", 0.0)))
            charged_usd = min(actual_cost, self.budget.remaining("fast"))
        if charged_usd > 0.0:
            self.budget.charge("fast", charged_usd)
            self.capsule.save_budget(self.budget)

        self.last_trace = {
            "episode_id": event.episode_id,
            "input": {
                "text": event.text,
                "person": event.person,
                "addressed": event.addressed,
                "urgency": event.urgency,
                "user_focused": event.user_focused,
                "user_frustrated": event.user_frustrated,
                "quiet_hours": event.quiet_hours,
                "created_at": event.created_at,
            },
            "injection_detected": injection_flag,
            "is_pure_question": is_pure_question,
            "trusted": trusted,
            "attention_gate": {
                "base_tact": self.attention.base_tact,
                "unanswered_before": unanswered_before,
                "unanswered_at_gate": unanswered_at_gate,
                "habit_weight": habit_weight,
                "effective_urgency": effective_urgency,
                "tact_threshold": threshold,
                "critical_urgency_cutoff": CRITICAL_URGENCY,
                "speak_allowed": speak_allowed,
                "gate_reason": gate_reason,
                "attention_note": attention_note,
            },
            "memory_lookup": {
                "active_facts": facts,
                "recalled_hits": [
                    {"id": h.id, "text": h.text, "created_at": h.created_at} for h in recalled_hits
                ],
                "lessons": lessons,
            },
            "decision": {
                "mode": decision.mode,
                "reply": decision.reply,
                "intent_goal": decision.intent_goal,
                "intent_priority": decision.intent_priority,
            },
            "llm_called": llm_trace is not None,
            "llm_trace": llm_trace,
        }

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
                f"intent-{len(intents)}",
                decision.intent_goal,
                care=decision.intent_priority,
                pressing=max(0.70, decision.intent_priority),
                now=event.created_at,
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
        slow_cost_usd: float | None = None,
    ) -> str:
        """Record a concrete lesson on fault and mutate affected intent."""
        if self.budget.remaining("slow") <= 0.0 or (
            slow_cost_usd is not None and not self.budget.can_spend("slow", slow_cost_usd)
        ):
            self.capsule.append_chronicle(
                "slow_budget_exhausted",
                {"op": "operational_reflection", "fault_class": fault_class},
            )
            return ""

        slow_client = getattr(self.slow_brain, "client", None)
        before_cost = float(getattr(slow_client, "total_cost_usd", 0.0)) if slow_client is not None else 0.0
        lesson = self.slow_brain.reflect_failure(fault_class, detail)
        after_cost = float(getattr(slow_client, "total_cost_usd", 0.0)) if slow_client is not None else 0.0
        delta = max(0.0, round(after_cost - before_cost, 8))
        charged = min(delta, self.budget.remaining("slow")) if delta > 0.0 else 0.0
        if charged > 0.0:
            self.budget.charge("slow", charged)
            self.capsule.save_budget(self.budget)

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
        slow_cost_usd: float | None = None,
    ) -> int:
        """Consolidate trusted episodes into Temporal Facts and prune done/dropped intents."""
        if self.budget.remaining("slow") <= 0.0 or (
            slow_cost_usd is not None and not self.budget.can_spend("slow", slow_cost_usd)
        ):
            self.capsule.append_chronicle(
                "slow_budget_exhausted", {"op": "run_dream_cycle"}
            )
            return 0

        slow_client = getattr(self.slow_brain, "client", None)
        before_cost = float(getattr(slow_client, "total_cost_usd", 0.0)) if slow_client is not None else 0.0

        trusted_eps = [
            (eid, text, ts)
            for eid, text, ts in episodes
            if not is_injection(text) and self.memory.is_trusted_episode(eid)
        ]
        ts_map = {eid: ts for eid, _, ts in trusted_eps}

        extracted_count = 0
        if trusted_eps:
            triples = self.slow_brain.extract_facts_batch(
                [(eid, text) for eid, text, _ in trusted_eps]
            )
            for episode_id, predicate, value in triples:
                if episode_id not in ts_map:
                    continue
                self.memory.upsert_fact(
                    predicate,
                    value,
                    episode_id=episode_id,
                    valid_from=ts_map[episode_id],
                )
                extracted_count += 1

        after_cost = float(getattr(slow_client, "total_cost_usd", 0.0)) if slow_client is not None else 0.0
        delta = max(0.0, round(after_cost - before_cost, 8))
        charged = min(delta, self.budget.remaining("slow")) if delta > 0.0 else 0.0
        if charged > 0.0:
            self.budget.charge("slow", charged)
            self.capsule.save_budget(self.budget)

        intents = self.capsule.load_intents()
        pruned = [it for it in intents if it.status not in ("done", "dropped")]
        if len(pruned) != len(intents):
            self.capsule.save_intents(pruned)

        self.capsule.append_chronicle(
            "dream_cycle",
            {"episodes_reviewed": len(episodes), "facts_upserted": extracted_count},
        )
        return extracted_count

    async def step_intent(
        self,
        *,
        now: float | None = None,
        puppet_runner: Callable[[Path, dict[str, object]], dict[str, object]] | None = None,
    ) -> dict[str, object] | None:
        """Execute one real planned step on the highest-priority active or waiting intent."""
        intents = self.capsule.load_intents()
        active = [it for it in intents if it.status == "active"]
        candidates = active if active else [it for it in intents if it.status == "waiting"]
        if not candidates:
            return None

        target = max(candidates, key=lambda it: it.priority)
        slow_client = getattr(self.slow_brain, "client", None)
        if slow_client is not None and self.budget.remaining("slow") <= 0.0:
            self.capsule.append_chronicle(
                "slow_budget_exhausted", {"op": "step_intent", "intent_id": target.id}
            )
            return {
                "intent_id": target.id,
                "goal": target.goal,
                "status": "budget_exhausted",
                "action": "budget_exhausted",
                "note": "Slow budget exhausted.",
            }

        recalled = [h.text for h in self.memory.search_fts(target.goal, limit=4)]
        active_facts = self.memory.active_facts()
        puppets = (
            sorted(p.name for p in self.capsule.puppets_dir.iterdir() if p.is_file())
            if self.capsule.puppets_dir.is_dir()
            else []
        )

        before_cost = float(getattr(slow_client, "total_cost_usd", 0.0)) if slow_client is not None else 0.0
        plan = self.slow_brain.plan_intent_step(
            target.goal,
            target.why,
            steps_taken=list(target.steps),
            active_facts=active_facts,
            recalled=recalled,
            puppets=puppets,
        )
        after_cost = float(getattr(slow_client, "total_cost_usd", 0.0)) if slow_client is not None else 0.0
        delta = max(0.0, round(after_cost - before_cost, 8))
        charged = min(delta, self.budget.remaining("slow")) if delta > 0.0 else 0.0
        if charged > 0.0:
            self.budget.charge("slow", charged)
            self.capsule.save_budget(self.budget)

        action = str(plan.get("action") or "note")
        note = str(plan.get("note") or "")
        next_status = str(plan.get("next_status") or target.status)
        if next_status not in ("active", "waiting", "parked", "dropped", "done"):
            next_status = target.status

        ts_val = time.time() if now is None else now
        step_record: dict[str, object] = {
            "ts": ts_val,
            "action": action,
            "note": note,
        }

        if action == "run_puppet":
            puppet_name = str(plan.get("puppet") or "").strip()
            payload_raw = plan.get("payload")
            payload: dict[str, object] = payload_raw if isinstance(payload_raw, dict) else {}
            puppets_root = self.capsule.puppets_dir.resolve()
            valid_name = (
                bool(puppet_name)
                and Path(puppet_name).name == puppet_name
                and "/" not in puppet_name
                and "\\" not in puppet_name
            )
            script_path = (puppets_root / puppet_name).resolve() if valid_name else puppets_root
            if (
                valid_name
                and puppet_runner is not None
                and script_path.parent == puppets_root
                and script_path.is_file()
            ):
                res = puppet_runner(script_path, payload)
                step_record["puppet"] = puppet_name
                step_record["result"] = res
            else:
                step_record["error"] = f"Puppet unavailable or invalid: {puppet_name!r}"
                if next_status == "done":
                    next_status = "waiting"
        elif action == "reflect":
            fcls = str(plan.get("fault_class") or "intent_reflection")
            detail = str(plan.get("detail") or target.goal)
            lesson = await self.run_operational_reflection(fcls, detail)
            step_record["fault_class"] = fcls
            step_record["lesson"] = lesson
        elif action == "ask_user":
            question = str(plan.get("question") or note or f"Clarify: {target.goal}")
            self.attention.upsert(
                f"ask-{target.id}",
                question,
                care=0.85,
                pressing=0.85,
                now=ts_val,
            )
            step_record["question"] = question

        step_record["next_status"] = next_status
        target.status = next_status  # type: ignore[assignment]
        target.steps.append(step_record)
        target.updated_at = ts_val
        if target.status == "done":
            self.attention.mark_carried(f"ask-{target.id}")
            self.attention.mark_carried(f"due-{target.id}")
        self.capsule.save_intents(intents)

        summary_payload = {
            "intent_id": target.id,
            "goal": target.goal,
            "status": target.status,
            **step_record,
        }
        self.capsule.append_chronicle("goal_step", summary_payload)
        return summary_payload

    async def tick_proactive(
        self,
        *,
        now: float | None = None,
        user_focused: bool = False,
        user_frustrated: bool = False,
        quiet_hours: bool = False,
    ) -> list[dict[str, object]]:
        """Autonomously check AttentionItems & due intents; speak only when tact allows."""
        ts = time.time() if now is None else now
        for it in self.capsule.load_intents():
            due_key = f"due-{it.id}"
            if (
                it.due_at is not None
                and ts >= it.due_at
                and it.status in ("active", "waiting")
                and due_key not in self.attention.items
            ):
                self.attention.upsert(
                    due_key,
                    it.goal,
                    care=0.90,
                    pressing=0.90,
                    now=ts,
                )

        for item in self.attention.items.values():
            item.decay(ts)

        candidates = [
            it
            for it in self.attention.items.values()
            if not it.carried and it.effective_urgency > 0.15
        ]
        if not candidates:
            return []

        top = max(candidates, key=lambda it: it.effective_urgency)
        urg = top.effective_urgency
        if not self.attention.should_speak(
            person=True,
            addressed=False,
            urgency=urg,
            user_focused=user_focused,
            user_frustrated=user_frustrated,
            quiet_hours=quiet_hours,
        ):
            return []

        if self.budget.remaining("fast") <= 0.0:
            self.capsule.append_chronicle("fast_budget_exhausted", {"op": "tick_proactive"})
            return []

        client_obj = getattr(self.fast_brain, "client", None)
        if client_obj is not None and hasattr(client_obj, "last_trace"):
            client_obj.last_trace = None

        reply = self.fast_brain.speak_proactive(
            item_summary=top.summary,
            facts=self.memory.active_facts(),
            lessons=self.memory.lessons_for("general"),
            attention_note=self.attention.verbalize(now=ts),
        )
        llm_trace = getattr(client_obj, "last_trace", None)
        charged_usd = 0.0
        if isinstance(llm_trace, dict):
            actual_cost = max(0.0, float(llm_trace.get("cost_usd", 0.0)))
            charged_usd = min(actual_cost, self.budget.remaining("fast"))
        if charged_usd > 0.0:
            self.budget.charge("fast", charged_usd)
            self.capsule.save_budget(self.budget)

        self.attention.record_proactive_outreach(top.key)
        outreach = {
            "key": top.key,
            "summary": top.summary,
            "reply": reply,
            "urgency": round(urg, 4),
            "cost_usd": charged_usd,
            "llm_trace": llm_trace,
        }
        self.capsule.append_chronicle(
            "proactive_outreach",
            {
                "key": top.key,
                "summary": top.summary,
                "reply": reply,
                "urgency": round(urg, 4),
                "cost_usd": charged_usd,
            },
        )
        await self.bus.publish_control(
            Event(kind="proactive_outreach", payload={"key": top.key, "reply": reply})
        )
        return [outreach]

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
