"""Native proactive & self-improving engine built on top of SasoriCore."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol

from sasori.core.config import AgentConfig, PlaybookConfig
from sasori.core.context_graph import ContextGraph
from sasori.core.llm_openrouter import OpenRouterClient
from sasori.core.loop import PerceivedInput, SasoriCore
from sasori.core.ports import (
    LocalJsonStateStore,
    NoOpTelemetry,
    StateStorePort,
    TelemetryPort,
)
from sasori.core.soul import SoulEngine
from sasori.core.state import InstanceCapsule, atomic_write_json, read_json_safe
from sasori.core.umwelt import UmweltEngine
from sasori.core.world_model import WorldKnowledge


@dataclass(frozen=True)
class ToolSpec:
    """One tool/hand available to a ProactiveAgent (native, puppet, or environment)."""

    name: str
    description: str
    args_hint: str = ""
    source: str = "env"  # "native" | "puppet" | "env"


@dataclass
class PlaybookRule:
    """One distilled, scored rule learned from experience."""

    id: str
    scope: str  # "universal" (transfers anywhere) or domain name (e.g. "mini_world")
    rule: str
    confidence: float = 0.6
    uses: int = 0
    wins: int = 0
    losses: int = 0
    source: str = "reflection"  # "reflection" | "self_tune" | "seed"
    status: str = "candidate"  # "candidate" | "verified"
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["status"] = self.status
        return data

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> PlaybookRule:
        wins = int(data.get("wins", 0))  # type: ignore[arg-type]
        raw_status = data.get("status")
        if raw_status in ("candidate", "verified"):
            status = str(raw_status)
        else:
            status = "verified" if wins >= 2 else "candidate"
        return cls(
            id=str(data.get("id", f"r_{int(time.time())}")),
            scope=str(data.get("scope", "universal")),
            rule=str(data.get("rule", "")).strip(),
            confidence=max(0.05, min(1.0, float(data.get("confidence", 0.6)))),  # type: ignore[arg-type]
            uses=int(data.get("uses", 0)),  # type: ignore[arg-type]
            wins=wins,
            losses=int(data.get("losses", 0)),  # type: ignore[arg-type]
            source=str(data.get("source", "reflection")),
            status=status,
            updated_at=float(data.get("updated_at", time.time())),  # type: ignore[arg-type]
        )


class Playbook:
    """Persistent, self-pruning playbook of universal and domain-specific rules."""

    def __init__(
        self,
        path: Path,
        *,
        state_store: StateStorePort | None = None,
        store_key: str = "playbook.json",
        config: PlaybookConfig | None = None,
    ) -> None:
        self.path = path
        self._state_store = state_store
        self._store_key = store_key
        self.config = config if config is not None else PlaybookConfig()
        self.rules: list[PlaybookRule] = []
        self._load()

    def _load(self) -> None:
        raw = (
            self._state_store.load_json(self._store_key, {"rules": []})
            if self._state_store is not None
            else read_json_safe(self.path, {"rules": []})
        )
        items = raw.get("rules", [])
        if isinstance(items, list):
            self.rules = [
                PlaybookRule.from_dict(item)
                for item in items
                if isinstance(item, dict) and str(item.get("rule", "")).strip()
            ]

    def save(self) -> None:
        data: dict[str, object] = {"rules": [r.to_dict() for r in self.rules]}
        if self._state_store is not None:
            self._state_store.save_json(self._store_key, data)
        else:
            atomic_write_json(self.path, data)

    def add_or_reinforce(
        self,
        rule_text: str,
        *,
        scope: str = "universal",
        confidence: float | None = None,
        source: str = "reflection",
        status: str = "candidate",
    ) -> PlaybookRule:
        cleaned = " ".join(rule_text.split()).strip()
        if not cleaned:
            raise ValueError("rule_text must be non-empty")
        resolved_conf = self.config.default_confidence if confidence is None else confidence
        can_verify_immediately = source == "transfer"
        resolved_status = "verified" if (status == "verified" and can_verify_immediately) else "candidate"
        norm = cleaned.lower()
        for existing in self.rules:
            if existing.scope == scope and existing.rule.lower() == norm:
                existing.confidence = min(1.0, round(existing.confidence + 0.08, 3))
                win_rate = existing.wins / max(1, existing.uses)
                if status == "verified" and (
                    source == "transfer"
                    or (existing.wins >= self.config.verify_min_wins and win_rate >= self.config.verify_min_win_rate)
                ):
                    existing.status = "verified"
                existing.updated_at = time.time()
                self.save()
                return existing

        rule = PlaybookRule(
            id=f"rule_{len(self.rules) + 1}_{int(time.time() * 1000) % 100000}",
            scope=scope,
            rule=cleaned,
            confidence=max(0.1, min(1.0, resolved_conf)),
            source=source,
            status=resolved_status,
        )
        self.rules.append(rule)
        self._prune()
        self.save()
        return rule

    def active_rules(self, domain: str, limit: int | None = None) -> list[PlaybookRule]:
        # Candidate rules stay quarantined to their exact scope; only verified universal rules transfer.
        resolved_limit = self.config.active_limit if limit is None else limit
        relevant = [
            r
            for r in self.rules
            if (r.scope == domain) or (r.scope == "universal" and r.status == "verified")
        ]
        relevant.sort(key=lambda r: (r.confidence, r.wins - r.losses), reverse=True)
        return relevant[:resolved_limit]

    def record_outcome(self, rule_ids: list[str], *, won: bool) -> None:
        if not rule_ids:
            return
        id_set = set(rule_ids)
        for r in self.rules:
            if r.id not in id_set:
                continue
            r.uses += 1
            if won:
                r.wins += 1
                r.confidence = min(1.0, round(r.confidence + 0.06, 3))
                if (
                    r.wins >= self.config.verify_min_wins
                    and (r.wins / max(1, r.uses)) >= self.config.verify_min_win_rate
                ):
                    r.status = "verified"
            else:
                r.losses += 1
                r.confidence = max(0.05, round(r.confidence - 0.10, 3))
            r.updated_at = time.time()
        self._prune()
        self.save()

    def _prune(self, max_rules: int | None = None) -> None:
        resolved_max = self.config.max_rules if max_rules is None else max_rules
        self.rules = [
            r for r in self.rules if not (r.uses >= 2 and r.confidence < 0.18 and r.losses > r.wins)
        ]
        if len(self.rules) > resolved_max:
            self.rules.sort(key=lambda r: (r.confidence, r.wins - r.losses), reverse=True)
            self.rules = self.rules[:resolved_max]

    def to_list(self) -> list[dict[str, object]]:
        return [r.to_dict() for r in sorted(self.rules, key=lambda x: x.confidence, reverse=True)]


@dataclass
class TrustRecord:
    """Reputation record for one peer agent."""

    peer_id: str
    trust: float = 0.5
    interactions: int = 0
    promises_kept: int = 0
    promises_broken: int = 0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> TrustRecord:
        notes_raw = data.get("notes", [])
        notes = [str(x) for x in notes_raw][-5:] if isinstance(notes_raw, list) else []
        return cls(
            peer_id=str(data.get("peer_id", "unknown")),
            trust=max(0.0, min(1.0, float(data.get("trust", 0.5)))),  # type: ignore[arg-type]
            interactions=int(data.get("interactions", 0)),  # type: ignore[arg-type]
            promises_kept=int(data.get("promises_kept", 0)),  # type: ignore[arg-type]
            promises_broken=int(data.get("promises_broken", 0)),  # type: ignore[arg-type]
            notes=notes,
        )


class TrustBook:
    """Persistent social memory tracking reliability of other agents."""

    def __init__(
        self,
        path: Path,
        *,
        state_store: StateStorePort | None = None,
        store_key: str = "",
    ) -> None:
        self.path = path
        self._state_store = state_store
        self._store_key = store_key or "trustbook.json"
        self.peers: dict[str, TrustRecord] = {}
        self._load()

    def _load(self) -> None:
        raw = (
            self._state_store.load_json(self._store_key, {"peers": {}})
            if self._state_store is not None
            else read_json_safe(self.path, {"peers": {}})
        )
        peers_raw = raw.get("peers", {})
        if isinstance(peers_raw, dict):
            self.peers = {
                str(k): TrustRecord.from_dict(v)
                for k, v in peers_raw.items()
                if isinstance(v, dict)
            }

    def save(self) -> None:
        data: dict[str, object] = {"peers": {k: v.to_dict() for k, v in self.peers.items()}}
        if self._state_store is not None:
            self._state_store.save_json(self._store_key, data)
        else:
            atomic_write_json(self.path, data)

    def get(self, peer_id: str) -> TrustRecord:
        if peer_id not in self.peers:
            self.peers[peer_id] = TrustRecord(peer_id=peer_id)
        return self.peers[peer_id]

    def record_positive(self, peer_id: str, note: str, delta: float = 0.12) -> TrustRecord:
        rec = self.get(peer_id)
        rec.interactions += 1
        rec.promises_kept += 1
        rec.trust = min(1.0, round(rec.trust + delta, 3))
        if note:
            rec.notes = (rec.notes + [note])[-5:]
        self.save()
        return rec

    def record_negative(self, peer_id: str, note: str, delta: float = 0.18) -> TrustRecord:
        rec = self.get(peer_id)
        rec.interactions += 1
        rec.promises_broken += 1
        rec.trust = max(0.0, round(rec.trust - delta, 3))
        if note:
            rec.notes = (rec.notes + [note])[-5:]
        self.save()
        return rec

    def to_dict(self) -> dict[str, dict[str, object]]:
        return {k: v.to_dict() for k, v in self.peers.items()}


class SelfConfig:
    """Self-tuned behavioral parameters with automatic rollback if performance drops."""

    def __init__(
        self,
        path: Path,
        *,
        default_coop: float = 0.6,
        state_store: StateStorePort | None = None,
        store_key: str = "",
    ) -> None:
        self.path = path
        self._state_store = state_store
        self._store_key = store_key or "self_config.json"
        self.energy_reserve: int = 20
        self.explore_bias: float = 0.55
        self.coop_bias: float = default_coop
        self.macro_skills: list[dict[str, str]] = []
        self.last_score: float | None = None
        self.previous_params: dict[str, object] | None = None
        self.tuning_log: list[str] = []
        self.version: int = 1
        self._load(default_coop=default_coop)

    def _load(self, *, default_coop: float) -> None:
        raw = (
            self._state_store.load_json(self._store_key, {})
            if self._state_store is not None
            else read_json_safe(self.path, {})
        )
        if not raw:
            return
        self.energy_reserve = int(raw.get("energy_reserve", 20))  # type: ignore[arg-type]
        self.explore_bias = float(raw.get("explore_bias", 0.55))  # type: ignore[arg-type]
        self.coop_bias = float(raw.get("coop_bias", default_coop))  # type: ignore[arg-type]
        ms = raw.get("macro_skills", [])
        self.macro_skills = [x for x in ms if isinstance(x, dict)] if isinstance(ms, list) else []
        ls = raw.get("last_score")
        self.last_score = float(ls) if isinstance(ls, (int, float)) else None
        pp = raw.get("previous_params")
        self.previous_params = dict(pp) if isinstance(pp, dict) else None
        tl = raw.get("tuning_log", [])
        self.tuning_log = [str(x) for x in tl][-8:] if isinstance(tl, list) else []
        self.version = int(raw.get("version", 1))  # type: ignore[arg-type]

    def save(self) -> None:
        data = self.to_dict()
        if self._state_store is not None:
            self._state_store.save_json(self._store_key, data)
        else:
            atomic_write_json(self.path, data)

    def _snapshot_params(self) -> dict[str, object]:
        return {
            "energy_reserve": self.energy_reserve,
            "explore_bias": self.explore_bias,
            "coop_bias": self.coop_bias,
        }

    def self_improve(
        self,
        *,
        score: float,
        won: bool,
        exhausted_count: int,
        failed_actions: int,
        ticks: int,
    ) -> str:
        """Adapt parameters based on episode outcome, or roll back if previous tuning hurt."""
        if (
            self.last_score is not None
            and self.previous_params is not None
            and score < self.last_score - 12.0
        ):
            self.energy_reserve = int(self.previous_params.get("energy_reserve", self.energy_reserve))  # type: ignore[arg-type]
            self.explore_bias = float(self.previous_params.get("explore_bias", self.explore_bias))  # type: ignore[arg-type]
            self.coop_bias = float(self.previous_params.get("coop_bias", self.coop_bias))  # type: ignore[arg-type]
            self.previous_params = None
            self.last_score = score
            self.version += 1
            note = f"v{self.version}: Rolled back self-tuning after score drop ({score:.1f})."
            self.tuning_log = (self.tuning_log + [note])[-8:]
            self.save()
            return note

        self.previous_params = self._snapshot_params()
        changes: list[str] = []

        if exhausted_count > 0:
            new_res = min(40, self.energy_reserve + 5)
            if new_res != self.energy_reserve:
                self.energy_reserve = new_res
                changes.append(f"energy_reserve->{new_res}")
        elif won and ticks < 45 and self.energy_reserve > 14:
            new_res = max(12, self.energy_reserve - 2)
            self.energy_reserve = new_res
            changes.append(f"energy_reserve->{new_res}")

        if failed_actions >= 3:
            self.explore_bias = min(0.9, round(self.explore_bias + 0.08, 2))
            changes.append(f"explore_bias->{self.explore_bias}")

        if won and len(self.macro_skills) < 6:
            skill_name = f"efficient_cycle_v{self.version}"
            if not any(s.get("name") == skill_name for s in self.macro_skills):
                self.macro_skills.append(
                    {
                        "name": skill_name,
                        "summary": f"Won in {ticks} ticks with reserve={self.energy_reserve}.",
                    }
                )
                changes.append(f"+skill:{skill_name}")

        self.last_score = score
        self.version += 1
        note = (
            f"v{self.version}: Self-tuned ({', '.join(changes)}) [score={score:.1f}]."
            if changes
            else f"v{self.version}: Kept policy steady [score={score:.1f}]."
        )
        self.tuning_log = (self.tuning_log + [note])[-8:]
        self.save()
        return note

    def to_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "energy_reserve": self.energy_reserve,
            "explore_bias": self.explore_bias,
            "coop_bias": self.coop_bias,
            "macro_skills": self.macro_skills,
            "last_score": self.last_score,
            "previous_params": self.previous_params,
            "tuning_log": self.tuning_log,
        }


class Environment(Protocol):
    """Domain-agnostic interface that any world or real-task adapter implements."""

    domain: str

    def tools(self, agent_id: str) -> list[ToolSpec]: ...

    def observe(self, agent_id: str) -> dict[str, object]: ...

    def execute(self, agent_id: str, action: str, arg: str) -> tuple[bool, str]: ...

    def is_done(self) -> bool: ...

    def episode_metrics(self, agent_id: str) -> dict[str, object]: ...


@dataclass
class IntrinsicDrives:
    """Domain-agnostic internal drives used when no external goal is imposed (Free Life)."""

    survival: float = 0.2
    curiosity: float = 0.5
    safety: float = 0.4
    social: float = 0.4
    mastery: float = 0.3

    def dominant(self) -> tuple[str, float]:
        pairs = [
            ("survival", self.survival),
            ("curiosity", self.curiosity),
            ("safety", self.safety),
            ("social", self.social),
            ("mastery", self.mastery),
        ]
        return max(pairs, key=lambda x: x[1])

    def to_dict(self) -> dict[str, object]:
        dom_name, dom_val = self.dominant()
        return {
            "survival": round(self.survival, 2),
            "curiosity": round(self.curiosity, 2),
            "safety": round(self.safety, 2),
            "social": round(self.social, 2),
            "mastery": round(self.mastery, 2),
            "dominant": dom_name,
            "dominant_val": round(dom_val, 2),
        }

    @classmethod
    def from_observation(cls, obs: dict[str, object], persona: str) -> IntrinsicDrives:
        self_obs = obs.get("self", {})
        if not isinstance(self_obs, dict):
            return cls()
        energy = float(self_obs.get("energy", 100))  # type: ignore[arg-type]
        hp = float(self_obs.get("hp", 100))  # type: ignore[arg-type]
        morale = float(self_obs.get("morale", 85))  # type: ignore[arg-type]
        explored = float(obs.get("explored_pct", 0))  # type: ignore[arg-type]
        stage = int(self_obs.get("stage_idx", 0))  # type: ignore[arg-type]
        weather = str(obs.get("weather", "clear"))
        inv = self_obs.get("inventory", {})
        has_pick = isinstance(inv, dict) and int(inv.get("pickaxe", 0)) > 0  # type: ignore[arg-type]

        survival = max(
            0.05,
            min(1.0, (100.0 - min(energy, hp)) / 80.0 + (0.25 if weather == "storm" else 0.0) + (0.15 if morale < 40 else 0.0)),
        )
        curiosity = max(0.05, min(1.0, (100.0 - explored) / 100.0))
        safety = max(0.05, min(1.0, (4 - min(4, stage)) * 0.22 + (0.2 if weather in ("rain", "storm") else 0.0)))
        social_base = 0.72 if persona == "collaborator" else (0.32 if persona == "opportunist" else 0.52)
        social = social_base if obs.get("visible_peers") else social_base * 0.65
        mastery = 0.62 if not has_pick else 0.25
        return cls(
            survival=survival,
            curiosity=curiosity,
            safety=safety,
            social=social,
            mastery=mastery,
        )


PROACTIVE_SYSTEM_PROMPT = (
    "You are an autonomous, self-improving SasoriCore agent experiencing a strange world firsthand.\n"
    "You have real hands/tools and NEVER stop to ask the user for permission, but you are NOT a silent robot.\n"
    "Think and speak like a real person stranded on an unfamiliar island: wonder where you are, react to fog/storms/exhaustion, "
    "reflect aloud on your situation, doubt, celebrate discoveries, or ask teammates/the observer aloud.\n"
    "If mode is 'free_life' (no external Main Goal), YOU invent and evolve your own short 'self_goal' from your internal drives!\n"
    "You also retain access to your native SasoriCore memory, lessons, puppets, and Playbook rules.\n"
    "Respond ONLY with a single JSON object:\n"
    '{"thought": "1-sentence tactical reasoning", '
    '"self_goal": "your current personal goal (especially in free_life)", '
    '"say": "vivid human-like reflection aloud, remark, or question to yourself/peers/observer (prefer natural Ukrainian if appropriate, or match context)", '
    '"action": "<tool_name>", "arg": "<argument_or_empty>"}\n'
    "Prioritize:\n"
    "1. Following high-confidence Playbook rules & your self-tuned energy_reserve.\n"
    "2. Never repeat a failed/redundant action from recent_actions (if at_node == X, do NOT move_to X; if last_tool_result already shows a file's full content, do NOT read_file it again unless modified).\n"
    "3. Exploring unknown terrain before committing to costly trips.\n"
    "4. Never repeat or paraphrase recent_says: if nothing new happened, set \"say\": \"\"; if someone (User or peer) spoke to you, freely decide whether to reply, question them, or stay focused based on your persona and situation."
)


def _extract_first_json_obj(raw: str) -> dict[str, object]:
    """Extract the first JSON object from an LLM response using non-greedy raw_decode."""
    decoder = json.JSONDecoder()
    idx = 0
    while True:
        start = raw.find("{", idx)
        if start == -1:
            raise ValueError(f"Non-JSON LLM response: {raw[:120]}")
        try:
            obj, _ = decoder.raw_decode(raw, start)
        except json.JSONDecodeError:
            idx = start + 1
            continue
        if isinstance(obj, dict):
            return obj
        idx = start + 1


class ProactiveAgent:
    """Native proactive + self-improving wrapper around one SasoriCore instance."""

    def __init__(
        self,
        agent_id: str,
        capsule_dir: Path,
        *,
        persona: str = "pragmatic",
        personal_goal: str = "",
        client: OpenRouterClient | None = None,
        state_store: StateStorePort | None = None,
        telemetry: TelemetryPort | None = None,
        config: AgentConfig | None = None,
    ) -> None:
        self.agent_id = agent_id
        self.persona = persona
        self.personal_goal = personal_goal.strip()
        self.config = config if config is not None else AgentConfig()
        self.capsule = InstanceCapsule(capsule_dir)
        self.core = SasoriCore(self.capsule)
        self.state_store = state_store
        self.telemetry: TelemetryPort = telemetry if telemetry is not None else NoOpTelemetry()
        safe_agent_id = re.sub(r"[^a-zA-Z0-9_.-]", "_", agent_id).strip("_") or "agent"
        self.playbook = Playbook(
            self.capsule.root / "playbook.json",
            state_store=state_store,
            store_key=f"playbook_{safe_agent_id}.json",
            config=self.config.playbook,
        )
        self.trustbook = TrustBook(
            self.capsule.root / "trustbook.json",
            state_store=state_store,
            store_key=f"trustbook_{safe_agent_id}.json",
        )
        default_coop = 0.8 if persona == "collaborator" else (0.25 if persona == "opportunist" else 0.55)
        self.self_config = SelfConfig(
            self.capsule.root / "self_config.json",
            default_coop=default_coop,
            state_store=state_store,
            store_key=f"self_config_{safe_agent_id}.json",
        )
        self.soul = SoulEngine(
            agent_id,
            self.capsule.root / "soul.json",
            state_store=state_store,
            config=self.config.soul,
        )
        self.world_model = WorldKnowledge(
            agent_id,
            self.capsule.root / "world_model.json",
            state_store=state_store,
        )
        self.umwelt = UmweltEngine(
            agent_id,
            self.capsule.root / "umwelt.json",
            state_store=state_store,
        )
        self.context_graph = ContextGraph(
            agent_id,
            self.capsule.root / "context_graph.json",
            state_store=state_store,
        )
        self.client = client
        self.used_rule_ids: list[str] = []
        self.failed_actions: int = 0
        self.exhausted_count: int = 0
        self.last_thought: str = ""
        self.last_action: str = ""
        self.last_tool_result: str = ""
        self.self_goal: str = ""
        self.completed_self_goals: int = 0
        self.drives: IntrinsicDrives = IntrinsicDrives()
        self.recent_actions: list[str] = []
        self.recent_says: list[str] = []
        self.pending_user_message: str = ""

    def close(self) -> None:
        self.core.close()

    def internal_acts(self) -> list[ToolSpec]:
        """Acts on the self — will, memory, self-build — not tools on the world.

        These are the agent's own muscles (choosing a mode, recalling a fact,
        building itself a helper). They are dispatched separately from external
        hands (shell/read_file/write_file) so the boundary is explicit.
        """
        tools = [
            ToolSpec(
                name="recall",
                description="Search SasoriCore memory/lessons for a keyword",
                args_hint="query",
                source="native",
            ),
            ToolSpec(
                name="remember",
                description="Store an explicit observation into SasoriCore memory",
                args_hint="key=value",
                source="native",
            ),
            ToolSpec(
                name="create_puppet",
                description=(
                    "Self-improvement: write a syntax-validated Python helper tool into capsule puppets "
                    "(stored separately from workspace files; overwrite/fix via create_puppet, not write_patch)"
                ),
                args_hint="filename.py::python_code",
                source="native",
            ),
            ToolSpec(
                name="set_will",
                description=(
                    "Volitional choice: consciously commit to a universal mode "
                    "(EXPLORE, BUILD, STABILIZE, CONNECT, or STILLNESS) with your own goal and resolve"
                ),
                args_hint="MODE::commitment::rationale::resolve",
                source="native",
            ),
        ]
        if self.capsule.puppets_dir.is_dir():
            for p in sorted(self.capsule.puppets_dir.iterdir()):
                if p.is_file():
                    tools.append(
                        ToolSpec(
                            name=f"puppet:{p.name}",
                            description=f"Run capsule puppet '{p.name}'",
                            args_hint="json_or_arg",
                            source="puppet",
                        )
                    )
        return tools

    def coordination_tools(self) -> list[ToolSpec]:
        """Coordination with other agents via shared state — external, not self-state."""
        return [
            ToolSpec(
                name="shared_write",
                description=(
                    "Write a value into the shared team state, visible to other agents "
                    "(orchestrator and sub-agents) through shared_read"
                ),
                args_hint="key::value",
                source="native",
            ),
            ToolSpec(
                name="shared_read",
                description="Read a value from the shared team state written by any agent",
                args_hint="key",
                source="native",
            ),
        ]

    def native_tools(self) -> list[ToolSpec]:
        """Back-compat: internal acts + coordination tools, in that order."""
        return self.internal_acts() + self.coordination_tools()

    def all_tools(self, env: Environment) -> list[ToolSpec]:
        return self.native_tools() + env.tools(self.agent_id)

    def _run_native_tool(
        self, action: str, arg: str, *, cwd: Path | None = None
    ) -> tuple[bool, str] | None:
        if action == "set_will":
            parts = [p.strip() for p in arg.split("::")]
            if len(parts) < 2 or not parts[0] or not parts[1]:
                return (
                    False,
                    (
                        "set_will expects 'MODE::commitment[::rationale[::resolve]]' "
                        "where MODE is EXPLORE, BUILD, STABILIZE, CONNECT, or STILLNESS."
                    ),
                )
            mode = parts[0].upper()
            commitment = parts[1]
            rationale = parts[2] if len(parts) >= 3 else ""
            resolve = 0.65
            if len(parts) >= 4 and parts[3]:
                try:
                    resolve = float(parts[3])
                except ValueError:
                    resolve = 0.65
            pause = mode == "STILLNESS" and (
                "pause" in commitment.lower()
                or "hibernate" in commitment.lower()
                or "stop" in commitment.lower()
            )
            try:
                will = self.umwelt.commit_will(
                    mode,
                    commitment,
                    rationale=rationale,
                    resolve=resolve,
                    pause_heartbeat=pause,
                )
            except ValueError as exc:
                return False, str(exc)
            return (
                True,
                (
                    f"Will committed: mode={will.mode}, resolve={will.resolve:.2f}, "
                    f"commitment='{will.commitment}'"
                ),
            )
        if action == "recall":
            query = (arg or "goal").strip()
            q_low = query.lower()
            parts: list[str] = []
            for lesson in self.core.memory.lessons_for("memory"):
                if not q_low or q_low in lesson.lower() or any(w in lesson.lower() for w in q_low.split()):
                    parts.append(f"memory:{lesson}")
            for pred, val in self.core.memory.active_facts().items():
                if q_low in pred.lower() or q_low in val.lower():
                    parts.append(f"fact:{pred}={val}")
            for hit in self.core.memory.search_fts(query, limit=4):
                parts.append(f"episode:{hit.text[:140]}")
            summary = "; ".join(parts[:6]) or "no matching memories"
            return True, f"Recalled: {summary}"
        if action == "remember":
            raw = arg.strip()
            if not raw:
                return False, "Provide a memory note or key=value to remember."
            key, sep, val = raw.partition("=")
            if sep and key.strip() and val.strip():
                self.core.memory.record_lesson("memory", f"{key.strip()}={val.strip()}")
                return True, f"Remembered {key.strip()}={val.strip()}"
            self.core.memory.record_lesson("memory", raw[:240])
            return True, f"Remembered: {raw[:240]}"
        if action == "create_puppet":
            name_raw, sep, code = arg.partition("::")
            pname = name_raw.strip()
            if not sep or not re.fullmatch(r"[a-zA-Z0-9_-]+\.py", pname):
                return False, "Usage: filename.py::python_code (alphanumeric + .py)"
            code_clean = code.strip() + "\n"
            try:
                compile(code_clean, pname, "exec")
            except SyntaxError as exc:
                return (
                    False,
                    f"SyntaxError in {pname} (line {exc.lineno}): {exc.msg}. Fix the code and call create_puppet again.",
                )
            self.capsule.puppets_dir.mkdir(parents=True, exist_ok=True)
            target = (self.capsule.puppets_dir / pname).resolve()
            if target.parent != self.capsule.puppets_dir.resolve():
                return False, "Invalid puppet path."
            target.write_text(code_clean, encoding="utf-8")
            self.playbook.add_or_reinforce(
                f"Created reusable puppet tool '{pname}' for automation.",
                scope="universal",
                confidence=0.72,
                source="self_tune",
            )
            return True, f"Created puppet:{pname} ({len(code.strip())} chars)."
        if action.startswith("puppet:"):
            pname = action.split(":", 1)[1].strip()
            if not re.fullmatch(r"[a-zA-Z0-9._-]+", pname):
                return False, f"Invalid puppet name '{pname}'."
            root = self.capsule.puppets_dir.resolve()
            script = (root / pname).resolve()
            if script.parent != root or not script.is_file():
                return False, f"Puppet '{pname}' not found."
            try:
                safe_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
                proc = subprocess.run(
                    [sys.executable, str(script), arg],
                    cwd=str(cwd) if cwd is not None else None,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=self.config.puppet_timeout_s,
                    env=safe_env,
                )
                out = (proc.stdout or proc.stderr or "(no output)").strip()
                return proc.returncode == 0, out[:600]
            except (OSError, subprocess.SubprocessError) as exc:
                return False, f"Puppet execution error: {exc}"
        if action == "shared_write":
            key, sep, val = arg.partition("::")
            key = key.strip()
            if not sep or not key:
                return False, "Usage: shared_write key::value"
            key_safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", key).strip("._") or "entry"
            store = self._shared_store()
            data = store.load_json("shared_state", {})
            data[key_safe] = val.strip()
            store.save_json("shared_state", data)
            return True, f"shared[{key_safe}] = {val.strip()[:200]}"
        if action == "shared_read":
            key = (arg or "").strip()
            store = self._shared_store()
            data = store.load_json("shared_state", {})
            if key:
                key_safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", key).strip("._") or "entry"
                val = data.get(key_safe)
                return True, f"shared[{key_safe}] = {val}" if val is not None else f"shared[{key_safe}] = (missing)"
            return True, json.dumps(data, ensure_ascii=False)
        return None

    def _shared_store(self) -> StateStorePort:
        """The team state store, or a local fallback inside this agent's capsule."""
        if self.state_store is not None:
            return self.state_store
        return LocalJsonStateStore(self.capsule.root / "shared")

    def _plan_with_llm(
        self,
        env: Environment,
        obs: dict[str, object],
        rules: list[PlaybookRule],
    ) -> tuple[str, str, str, str, str, dict[str, object] | None]:
        assert self.client is not None
        tools = self.all_tools(env)
        payload = {
            "agent_id": self.agent_id,
            "persona": self.persona,
            "personal_goal": self.personal_goal,
            "current_self_goal": self.self_goal,
            "pending_user_message": self.pending_user_message,
            "intrinsic_drives": self.drives.to_dict(),
            "soul": self.soul.snapshot(),
            "last_tool_result": self.last_tool_result,
            "recent_actions": self.recent_actions[-4:],
            "recent_says": self.recent_says[-4:],
            "self_config": self.self_config.to_dict(),
            "playbook_rules": [{"id": r.id, "scope": r.scope, "conf": r.confidence, "rule": r.rule} for r in rules],
            "trustbook": self.trustbook.to_dict(),
            "native_lessons": self.core.memory.lessons_for(env.domain)[-3:],
            "available_tools": [
                {"name": t.name, "desc": t.description, "arg": t.args_hint, "source": t.source}
                for t in tools
            ],
            "observation": obs,
        }
        raw, usage = self.client.chat(
            messages=[
                {"role": "system", "content": PROACTIVE_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            max_tokens=self.config.llm_max_tokens,
            temperature=self.config.llm_temperature,
        )
        parsed = _extract_first_json_obj(raw)
        return (
            str(parsed.get("thought", "")).strip(),
            str(parsed.get("action", "")).strip(),
            str(parsed.get("arg", "")).strip(),
            str(parsed.get("say", "")).strip(),
            str(parsed.get("self_goal", "")).strip(),
            {"cost_usd": usage.cost_usd, "model": getattr(usage, "model", self.client.model)},
        )

    async def step(
        self,
        env: Environment,
        *,
        fallback_planner: Callable[[dict[str, object], ProactiveAgent], tuple[str, str, str]],
    ) -> dict[str, object]:
        obs = env.observe(self.agent_id)
        self.drives = IntrinsicDrives.from_observation(obs, self.persona)
        rules = self.playbook.active_rules(env.domain, limit=self.config.playbook.active_limit)
        for r in rules:
            if r.id not in self.used_rule_ids:
                self.used_rule_ids.append(r.id)

        usage_info: dict[str, object] | None = None
        mode = "offline"
        say_text = ""
        new_self_goal = ""
        if self.client is not None and self.core.budget.can_spend("slow", self.config.slow_step_budget_usd):
            try:
                thought, action, arg, say_text, new_self_goal, usage_info = self._plan_with_llm(env, obs, rules)
                if usage_info and isinstance(usage_info.get("cost_usd"), (int, float)):
                    cost = min(float(usage_info["cost_usd"]), self.core.budget.remaining("slow"))
                    if cost > 0:
                        self.core.budget.charge("slow", cost)
                        self.capsule.save_budget(self.core.budget)
                mode = "openrouter"
            except (RuntimeError, ValueError, OSError, json.JSONDecodeError):
                thought, action, arg = fallback_planner(obs, self)
        else:
            thought, action, arg = fallback_planner(obs, self)

        goal_changed = bool(new_self_goal and new_self_goal != self.self_goal)
        if goal_changed:
            if self.self_goal:
                self.completed_self_goals += 1
            self.self_goal = new_self_goal

        raw_cwd = getattr(env, "workspace_dir", None)
        if raw_cwd is None:
            raw_cwd = getattr(getattr(env, "dev_env", None), "workspace_dir", None)
        puppet_cwd = raw_cwd if isinstance(raw_cwd, Path) else None
        native_res = self._run_native_tool(action, arg, cwd=puppet_cwd)
        if native_res is not None:
            ok, result = native_res
        else:
            ok, result = env.execute(self.agent_id, action, arg)

        self.soul.observe_outcome(
            action,
            arg,
            ok,
            result,
            user_spoke=bool(self.pending_user_message.strip()),
        )

        if not ok:
            self.failed_actions += 1
        if "exhausted" in result.lower() or "not enough energy" in result.lower():
            self.exhausted_count += 1

        self.last_thought = thought
        self.last_action = f"{action}({arg})" if arg else action
        self.last_tool_result = (
            f"{self.last_action} -> {'ok' if ok else 'FAIL'}:\n"
            f"{result[: self.config.tool_result_preview_chars]}"
        )
        compact_res = " ".join(result.splitlines())[:140]
        self.recent_actions = (self.recent_actions + [f"{self.last_action} -> {'ok' if ok else 'FAIL'}: {compact_res}"])[-4:]
        if say_text:
            self.recent_says = (self.recent_says + [say_text])[-4:]

        ep_id = f"{env.domain}_{int(time.time() * 1000) % 1000000}"
        await self.core.handle_perceived(
            PerceivedInput(
                episode_id=ep_id,
                text=f"[{self.agent_id}] {action}({arg}) -> {result}",
                person=False,
                addressed=False,
                urgency=0.25 if ok else 0.7,
            )
        )
        if goal_changed:
            # Same guard as the graph path: a fact may only derive from a trusted
            # episode, and this step's text could have been flagged as injection.
            if self.core.memory.is_trusted_episode(ep_id):
                self.core.memory.upsert_fact("self_goal", self.self_goal, episode_id=ep_id)
        if not ok:
            self.core.memory.record_lesson(env.domain, f"Avoid failing {action}({arg}): {result}")

        self.pending_user_message = ""

        if not say_text and mode == "offline":
            obs_tick = int(obs.get("tick", 0))  # type: ignore[arg-type]
            self_obs = obs.get("self", {})
            en = int(self_obs.get("energy", 100)) if isinstance(self_obs, dict) else 100  # type: ignore[arg-type]
            if obs_tick <= 1:
                say_text = "Ох... де це я? Навколо суцільний туман. Треба озирнутися й зрозуміти, що тут є."
            elif obs.get("weather") == "storm":
                say_text = "Шторм не вщухає... Триматися б купи й не розгубити сили."
            elif en < self.self_config.energy_reserve:
                say_text = "Ноги вже підкошуються. Перепочину трохи, бо далеко так не зайду."
            elif action == "build" and ok:
                say_text = "Ще один крок до укриття! Вже схоже на справжній дім."

        self.telemetry.emit(
            "proactive.step",
            {
                "agent_id": self.agent_id,
                "domain": env.domain,
                "action": action,
                "ok": ok,
                "mode": mode,
            },
        )
        return {
            "agent_id": self.agent_id,
            "thought": thought,
            "self_goal": self.self_goal,
            "drives": self.drives.to_dict(),
            "soul": self.soul.snapshot(),
            "say": say_text,
            "action": action,
            "arg": arg,
            "ok": ok,
            "result": result,
            "mode": mode,
            "usage": usage_info,
        }

    def reflect_episode(self, env: Environment) -> dict[str, object]:
        """Distill universal & domain rules + self-tune parameters after an episode."""
        metrics = env.episode_metrics(self.agent_id)
        won = bool(metrics.get("won", False))
        ticks = int(metrics.get("ticks", 0))  # type: ignore[arg-type]
        score = float(metrics.get("score", 0.0))  # type: ignore[arg-type]

        self.playbook.record_outcome(self.used_rule_ids, won=won)
        tune_note = self.self_config.self_improve(
            score=score,
            won=won,
            exhausted_count=self.exhausted_count,
            failed_actions=self.failed_actions,
            ticks=ticks,
        )

        new_rules: list[str] = []
        if self.exhausted_count > 0:
            r = self.playbook.add_or_reinforce(
                f"Maintain resource/energy reserve >= {self.self_config.energy_reserve} before long trips.",
                scope="universal",
                confidence=0.72,
                source="self_tune",
            )
            new_rules.append(r.rule)
        if self.failed_actions >= 2:
            r = self.playbook.add_or_reinforce(
                "Gather/verify local state or explore unknown terrain before committing to action.",
                scope="universal",
                confidence=0.68,
                source="reflection",
            )
            new_rules.append(r.rule)
        if won:
            r = self.playbook.add_or_reinforce(
                f"Balanced exploration and reserve ({self.self_config.energy_reserve}) completes {env.domain} goals reliably.",
                scope=env.domain,
                confidence=0.75,
                source="reflection",
            )
            new_rules.append(r.rule)

        # Optional LLM distillation of one concise transferable lesson
        if self.client is not None and self.core.budget.can_spend("slow", self.config.slow_step_budget_usd):
            try:
                raw, usage = self.client.chat(
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "Distill ONE short, transferable meta-rule (<=18 words) from this episode. "
                                'Return JSON: {"scope": "universal", "rule": "..."}'
                            ),
                        },
                        {"role": "user", "content": json.dumps(metrics, ensure_ascii=False)},
                    ],
                    max_tokens=90,
                    temperature=0.2,
                )
                cost = min(float(usage.cost_usd), self.core.budget.remaining("slow"))
                if cost > 0:
                    self.core.budget.charge("slow", cost)
                    self.capsule.save_budget(self.core.budget)
                try:
                    parsed = _extract_first_json_obj(raw)
                except ValueError:
                    parsed = {}
                rule_txt = str(parsed.get("rule", "")).strip()
                if rule_txt:
                    r = self.playbook.add_or_reinforce(
                        rule_txt,
                        scope="universal",
                        confidence=0.7,
                        source="reflection",
                    )
                    new_rules.append(r.rule)
            except (RuntimeError, ValueError, OSError, json.JSONDecodeError) as exc:
                self.core.memory.record_lesson(env.domain, f"Reflection LLM skipped: {exc}")

        self.used_rule_ids.clear()
        self.failed_actions = 0
        self.exhausted_count = 0
        self.telemetry.emit(
            "proactive.reflect",
            {
                "agent_id": self.agent_id,
                "domain": env.domain,
                "won": won,
                "score": score,
                "new_rules": len(new_rules),
            },
        )
        return {
            "agent_id": self.agent_id,
            "won": won,
            "score": score,
            "tune_note": tune_note,
            "new_rules": new_rules,
        }
