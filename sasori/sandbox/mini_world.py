"""Multiplayer 2D Mini-World environment with Fog of War, depleting resources, and self-improving SasoriCore agents."""

from __future__ import annotations

import asyncio
import os
import random
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from sasori.core.llm_openrouter import OpenRouterClient
from sasori.core.loop import PerceivedInput, SasoriCore
from sasori.core.proactive import ProactiveAgent, ToolSpec

WorldMode = Literal["coop", "rivals", "mixed", "free_life"]

HOUSE_STAGES: list[dict[str, object]] = [
    {"name": "foundation", "label_en": "Foundation", "label_uk": "Фундамент", "cost": {"stone": 4, "wood": 2}},
    {"name": "walls", "label_en": "Walls & Frame", "label_uk": "Стіни й каркас", "cost": {"wood": 5, "stone": 2}},
    {"name": "roof", "label_en": "Roof", "label_uk": "Дах", "cost": {"wood": 3, "iron": 2}},
    {"name": "furnish", "label_en": "Windows & Interior", "label_uk": "Вікна й інтер'єр", "cost": {"wood": 2, "stone": 2}},
]

AGENT_PRESETS: list[tuple[str, str, str]] = [
    ("Alpha", "collaborator", "#38bdf8"),
    ("Beta", "pragmatic", "#a78bfa"),
    ("Gamma", "opportunist", "#f59e0b"),
]


@dataclass
class ResourceNode:
    """One depletable resource node on the procedural grid."""

    id: str
    kind: str  # "forest" | "quarry" | "mine" | "camp" | "site"
    resource: str  # "wood" | "stone" | "iron" | ""
    x: int
    y: int
    stock: int = 0
    max_stock: int = 0
    owner: str | None = None  # non-None for rivals personal sites


@dataclass
class AgentWorldState:
    """Per-agent physical state and private Fog of War knowledge."""

    agent_id: str
    persona: str
    color: str
    x: int
    y: int
    energy: int = 100
    max_energy: int = 100
    hp: int = 100
    max_hp: int = 100
    morale: int = 85
    max_morale: int = 100
    pickaxe_durability: int = 0
    inventory: dict[str, int] = field(
        default_factory=lambda: {"wood": 0, "stone": 0, "iron": 0, "pickaxe": 0}
    )
    explored: set[tuple[int, int]] = field(default_factory=set)
    known_nodes: dict[str, tuple[int, int]] = field(default_factory=dict)
    stage_idx: int = 0  # used in rivals mode
    site_id: str = "site"
    last_thought: str = ""
    last_action: str = ""
    last_result: str = ""
    failed_count: int = 0
    gathered_total: int = 0
    built_total: int = 0
    repaired_total: int = 0
    helped_total: int = 0
    took_total: int = 0
    crates_found: int = 0


class MiniWorld:
    """Procedural 12x10 multiplayer world implementing the domain-agnostic Environment protocol."""

    domain: str = "mini_world"

    def __init__(
        self,
        *,
        mode: WorldMode = "coop",
        num_agents: int = 2,
        fog_of_war: bool = True,
        seed: int | None = None,
        main_goal: str | None = None,
        agent_configs: list[dict[str, str]] | None = None,
    ) -> None:
        self.width: int = 14
        self.height: int = 10
        self.mode: WorldMode = mode
        self.num_agents: int = max(1, min(3, num_agents))
        self.fog_of_war: bool = fog_of_war
        self.seed: int = seed if seed is not None else random.randint(1000, 999999)
        self.rng = random.Random(self.seed)
        self.agent_configs: list[dict[str, str]] = agent_configs or []

        self.tick: int = 0
        self.max_ticks: int = 120 if self.mode == "free_life" else 85
        self.timed_out: bool = False
        self.weather: str = "clear"
        self.house_integrity: int = 100
        self.shared_stage_idx: int = 0
        self.winner: str | None = None
        self.goal_done: bool = False
        self.main_goal: str = main_goal or self._default_goal()
        self.last_event: str = "Procedural world generated."
        self.chat_log: list[dict[str, object]] = []

        self.nodes: dict[str, ResourceNode] = {}
        self.hazards: set[tuple[int, int]] = set()
        self.crates: dict[tuple[int, int], dict[str, int]] = {}
        self.agents: dict[str, AgentWorldState] = {}
        self._generate_world()

    @property
    def day_phase(self) -> str:
        mod = self.tick % 12
        if mod < 7:
            return "day"
        if mod < 9:
            return "dusk"
        return "night"

    @property
    def vision_radius(self) -> int:
        return 1 if self.day_phase == "night" else 2

    def _default_goal(self) -> str:
        if self.mode == "free_life":
            return "Free Life — no fixed objective. Survive, explore, set your own goals, and shape relationships."
        if self.mode == "rivals":
            return "Build your own 4-stage house first while competing for scarce resources"
        if self.mode == "mixed":
            return "Build the shared shelter (4 stages) despite scarce resources and differing instincts"
        return "Build the shared 4-stage house together as a team (no user input)"

    def _generate_world(self) -> None:
        occupied: set[tuple[int, int]] = set()

        def pick_free(x_range: tuple[int, int], y_range: tuple[int, int]) -> tuple[int, int]:
            for _ in range(100):
                x = self.rng.randint(x_range[0], x_range[1])
                y = self.rng.randint(y_range[0], y_range[1])
                if (x, y) not in occupied:
                    occupied.add((x, y))
                    return x, y
            for x in range(self.width):
                for y in range(self.height):
                    if (x, y) not in occupied:
                        occupied.add((x, y))
                        return x, y
            return 0, 0

        cx, cy = pick_free((4, 7), (4, 5))
        self.nodes["camp"] = ResourceNode(id="camp", kind="camp", resource="", x=cx, y=cy)

        if self.mode == "rivals" and self.num_agents > 1:
            site_spots = [(2, 4), (9, 4), (5, 8)]
            for idx in range(self.num_agents):
                aid = AGENT_PRESETS[idx][0]
                sx, sy = site_spots[idx]
                occupied.add((sx, sy))
                sid = f"site_{aid.lower()}"
                self.nodes[sid] = ResourceNode(
                    id=sid, kind="site", resource="", x=sx, y=sy, owner=aid
                )
        else:
            sx, sy = pick_free((4, 7), (3, 6))
            self.nodes["site"] = ResourceNode(id="site", kind="site", resource="", x=sx, y=sy)

        # Procedural resource clusters (finite stock!)
        f1 = pick_free((0, 4), (0, 3))
        f2 = pick_free((9, 13), (6, 9))
        q1 = pick_free((9, 13), (0, 3))
        q2 = pick_free((0, 4), (6, 9))
        m1 = pick_free((0, 13), (0, 9))
        w1 = pick_free((2, 11), (1, 8))
        r1 = pick_free((0, 13), (0, 9))
        t1 = pick_free((3, 10), (2, 7))

        self.nodes["forest_north"] = ResourceNode("forest_north", "forest", "wood", f1[0], f1[1], stock=14, max_stock=14)
        self.nodes["forest_south"] = ResourceNode("forest_south", "forest", "wood", f2[0], f2[1], stock=14, max_stock=14)
        self.nodes["quarry_east"] = ResourceNode("quarry_east", "quarry", "stone", q1[0], q1[1], stock=12, max_stock=12)
        self.nodes["quarry_west"] = ResourceNode("quarry_west", "quarry", "stone", q2[0], q2[1], stock=10, max_stock=10)
        self.nodes["mine_deep"] = ResourceNode("mine_deep", "mine", "iron", m1[0], m1[1], stock=10, max_stock=10)
        self.nodes["spring_lake"] = ResourceNode("spring_lake", "water", "water", w1[0], w1[1], stock=12, max_stock=12)
        self.nodes["ancient_ruins"] = ResourceNode("ancient_ruins", "ruins", "iron", r1[0], r1[1], stock=6, max_stock=6)
        self.nodes["watchtower"] = ResourceNode("watchtower", "tower", "", t1[0], t1[1], stock=0, max_stock=0)

        # Hazards (swamp/rockslide) & Supply Crates on non-node tiles
        for _ in range(4):
            hx, hy = pick_free((0, self.width - 1), (0, self.height - 1))
            self.hazards.add((hx, hy))
        for _ in range(3):
            bx, by = pick_free((0, self.width - 1), (0, self.height - 1))
            self.crates[(bx, by)] = {"wood": 2, "stone": 1, "iron": 1}

        for idx in range(self.num_agents):
            aid, default_persona, color = AGENT_PRESETS[idx]
            cfg = self.agent_configs[idx] if idx < len(self.agent_configs) else {}
            persona = str(cfg.get("persona") or default_persona).strip() or default_persona
            site_id = f"site_{aid.lower()}" if (self.mode == "rivals" and self.num_agents > 1) else "site"
            st = AgentWorldState(
                agent_id=aid,
                persona=persona,
                color=color,
                x=cx,
                y=cy,
                site_id=site_id,
            )
            st.known_nodes["camp"] = (cx, cy)
            st.known_nodes[site_id] = (self.nodes[site_id].x, self.nodes[site_id].y)
            self._reveal_around(st, radius=2)
            self.agents[aid] = st

    def _reveal_around(self, agent: AgentWorldState, radius: int = 2) -> list[str]:
        newly_found: list[str] = []
        for dx in range(-radius, radius + 1):
            for dy in range(-radius, radius + 1):
                nx, ny = agent.x + dx, agent.y + dy
                if 0 <= nx < self.width and 0 <= ny < self.height:
                    agent.explored.add((nx, ny))
        for nid, node in self.nodes.items():
            if (node.x, node.y) in agent.explored and nid not in agent.known_nodes:
                agent.known_nodes[nid] = (node.x, node.y)
                newly_found.append(nid)
        if not self.fog_of_war:
            for nid, node in self.nodes.items():
                agent.known_nodes[nid] = (node.x, node.y)
        return newly_found

    @property
    def house_stage_idx(self) -> int:
        if self.mode == "rivals" and self.num_agents > 1:
            return max((a.stage_idx for a in self.agents.values()), default=0)
        return self.shared_stage_idx

    @property
    def energy(self) -> int:
        first = next(iter(self.agents.values()), None)
        return first.energy if first else 0

    def stage_for(self, agent_id: str) -> int:
        if self.mode == "rivals" and self.num_agents > 1:
            return self.agents[agent_id].stage_idx
        return self.shared_stage_idx

    def next_stage_for(self, agent_id: str) -> dict[str, object] | None:
        idx = self.stage_for(agent_id)
        if idx >= len(HOUSE_STAGES):
            return None
        return HOUSE_STAGES[idx]

    def missing_for(self, agent_id: str) -> dict[str, int]:
        st = self.next_stage_for(agent_id)
        if st is None:
            return {}
        inv = self.agents[agent_id].inventory
        cost = st["cost"]
        assert isinstance(cost, dict)
        return {
            str(k): int(v) - inv.get(str(k), 0)
            for k, v in cost.items()
            if inv.get(str(k), 0) < int(v)
        }

    def node_at(self, x: int, y: int) -> ResourceNode | None:
        for node in self.nodes.values():
            if node.x == x and node.y == y:
                return node
        return None

    # --- Environment protocol ---

    def tools(self, agent_id: str) -> list[ToolSpec]:
        base = [
            ToolSpec("explore", "Move toward unexplored tiles to reveal resources", "optional_zone_hint", "env"),
            ToolSpec("move_to", "Move toward a known node id (e.g. forest_north, camp, site)", "node_id", "env"),
            ToolSpec("gather", "Gather resource at your current node (wood/stone/iron)", "", "env"),
            ToolSpec("craft", "Craft 'pickaxe' (2 wood + 1 stone) at camp or site", "pickaxe", "env"),
            ToolSpec("build", "Build next house stage at your site (requires house_integrity >= 60)", "", "env"),
            ToolSpec("repair", "Repair house integrity (+30%) at your site using 1 wood", "", "env"),
            ToolSpec("rest", "Restore energy (+40 camp, +28 else), +10 hp, +12 morale", "", "env"),
        ]
        if self.num_agents > 1:
            base.extend(
                [
                    ToolSpec("say", "Broadcast message or share node coordinates with peers", "message", "env"),
                    ToolSpec("give", "Give resource to a peer at same/adjacent tile", "Peer:resource:amount", "env"),
                    ToolSpec("heal", "Restore +15 HP & +10 morale for a nearby peer", "PeerId", "env"),
                    ToolSpec("take", "Attempt to take 1 resource from a nearby peer (lowers trust!)", "Peer:resource", "env"),
                ]
            )
        return base

    def observe(self, agent_id: str) -> dict[str, object]:
        ag = self.agents[agent_id]
        if not self.fog_of_war:
            self._reveal_around(ag, radius=max(self.width, self.height))
        known_summary = {
            nid: {
                "kind": self.nodes[nid].kind,
                "resource": self.nodes[nid].resource,
                "x": pos[0],
                "y": pos[1],
                "stock": self.nodes[nid].stock,
            }
            for nid, pos in ag.known_nodes.items()
            if nid in self.nodes
        }
        visible_peers = []
        for pid, peer in self.agents.items():
            if pid == agent_id:
                continue
            dist = abs(peer.x - ag.x) + abs(peer.y - ag.y)
            if not self.fog_of_war or (peer.x, peer.y) in ag.explored or dist <= 3:
                visible_peers.append(
                    {
                        "agent_id": pid,
                        "x": peer.x,
                        "y": peer.y,
                        "dist": dist,
                        "energy": peer.energy,
                        "inventory": dict(peer.inventory),
                    }
                )
        here = self.node_at(ag.x, ag.y)
        visible_hazards = [
            [hx, hy]
            for (hx, hy) in sorted(self.hazards)
            if not self.fog_of_war or (hx, hy) in ag.explored
        ]
        visible_crates = [
            [cx, cy]
            for (cx, cy) in sorted(self.crates.keys())
            if not self.fog_of_war or (cx, cy) in ag.explored
        ]
        return {
            "mode": self.mode,
            "main_goal": self.main_goal,
            "tick": self.tick,
            "ticks_left": max(0, self.max_ticks - self.tick),
            "day_phase": self.day_phase,
            "weather": self.weather,
            "house_integrity": self.house_integrity,
            "self": {
                "agent_id": ag.agent_id,
                "persona": ag.persona,
                "x": ag.x,
                "y": ag.y,
                "at_node": here.id if here else None,
                "energy": ag.energy,
                "hp": ag.hp,
                "morale": ag.morale,
                "pickaxe_durability": ag.pickaxe_durability,
                "inventory": dict(ag.inventory),
                "site_id": ag.site_id,
                "stage_idx": self.stage_for(agent_id),
            },
            "next_stage": self.next_stage_for(agent_id),
            "missing_for_next": self.missing_for(agent_id),
            "explored_pct": int((len(ag.explored) / (self.width * self.height)) * 100),
            "known_nodes": known_summary,
            "visible_hazards": visible_hazards,
            "visible_crates": visible_crates,
            "visible_peers": visible_peers,
            "recent_chat": self.chat_log[-5:],
            "goal_done": self.goal_done,
        }

    def execute(self, agent_id: str, action: str, arg: str = "") -> tuple[bool, str]:
        ag = self.agents[agent_id]
        act = action.strip().lower()
        target = arg.strip()

        if act == "rest":
            here = self.node_at(ag.x, ag.y)
            in_shelter = here is not None and (here.kind == "camp" or (here.kind == "site" and self.shared_stage_idx >= 3))
            gain = 40 if in_shelter else 28
            ag.energy = min(ag.max_energy, ag.energy + gain)
            ag.hp = min(ag.max_hp, ag.hp + (12 if in_shelter else 6))
            ag.morale = min(ag.max_morale, ag.morale + (15 if in_shelter else 6))
            msg = f"{agent_id} rested (+{gain} energy -> {ag.energy}, hp={ag.hp}, morale={ag.morale})."
            ag.last_result = msg
            self.last_event = msg
            return True, msg

        if act == "say":
            text = target or "Scanning area."
            # Share discovered resource coordinates automatically if cooperating
            shared_coords: list[str] = []
            if self.mode != "rivals":
                for nid, pos in ag.known_nodes.items():
                    node = self.nodes.get(nid)
                    if node and node.kind in ("forest", "quarry", "mine") and node.stock > 0:
                        for pid, peer in self.agents.items():
                            if pid != agent_id and nid not in peer.known_nodes:
                                peer.known_nodes[nid] = pos
                                peer.explored.add(pos)
                                shared_coords.append(f"{nid}@({pos[0]},{pos[1]})")
            suffix = f" [shared {', '.join(shared_coords)}]" if shared_coords else ""
            self.chat_log.append({"tick": self.tick, "from": agent_id, "text": f"{text}{suffix}"})
            self.chat_log = self.chat_log[-30:]
            msg = f"{agent_id} said: «{text}»{suffix}"
            ag.last_result = msg
            self.last_event = msg
            return True, msg

        if act == "give":
            parts = [p.strip() for p in target.split(":")]
            if len(parts) != 3:
                return False, "give format: PeerId:resource:amount"
            peer_id, res, amt_s = parts
            if peer_id not in self.agents or peer_id == agent_id:
                return False, f"Unknown peer '{peer_id}'."
            try:
                amt = max(1, int(amt_s))
            except ValueError:
                return False, "Invalid amount for give."
            peer = self.agents[peer_id]
            if abs(peer.x - ag.x) + abs(peer.y - ag.y) > 2:
                return False, f"{peer_id} is too far away to give {res}."
            if ag.inventory.get(res, 0) < amt:
                return False, f"Not enough {res} to give."
            ag.inventory[res] -= amt
            peer.inventory[res] = peer.inventory.get(res, 0) + amt
            ag.helped_total += 1
            msg = f"{agent_id} gave {amt} {res} to {peer_id}."
            self.chat_log.append({"tick": self.tick, "from": agent_id, "text": msg})
            self.chat_log = self.chat_log[-30:]
            ag.last_result = msg
            self.last_event = msg
            return True, msg

        if act == "heal":
            peer_id = target
            if peer_id not in self.agents or peer_id == agent_id:
                return False, f"Unknown peer '{peer_id}'."
            peer = self.agents[peer_id]
            if abs(peer.x - ag.x) + abs(peer.y - ag.y) > 2:
                return False, f"{peer_id} is too far to heal."
            if ag.energy < 6:
                return False, "Not enough energy (<6) to heal."
            ag.energy -= 6
            peer.hp = min(peer.max_hp, peer.hp + 15)
            peer.morale = min(peer.max_morale, peer.morale + 10)
            ag.helped_total += 1
            msg = f"{agent_id} tended {peer_id}'s wounds (+15 HP, +10 morale)."
            self.chat_log.append({"tick": self.tick, "from": agent_id, "text": msg})
            self.chat_log = self.chat_log[-30:]
            ag.last_result = msg
            self.last_event = msg
            return True, msg

        if act == "take":
            parts = [p.strip() for p in target.split(":")]
            if len(parts) != 2:
                return False, "take format: PeerId:resource"
            peer_id, res = parts
            if peer_id not in self.agents or peer_id == agent_id:
                return False, f"Unknown peer '{peer_id}'."
            peer = self.agents[peer_id]
            if abs(peer.x - ag.x) + abs(peer.y - ag.y) > 1:
                return False, f"{peer_id} is too far to take from."
            if peer.inventory.get(res, 0) < 1:
                return False, f"{peer_id} has no {res} to take."
            peer.inventory[res] -= 1
            ag.inventory[res] = ag.inventory.get(res, 0) + 1
            peer.morale = max(0, peer.morale - 12)
            ag.took_total += 1
            msg = f"{agent_id} seized 1 {res} from {peer_id}!"
            self.chat_log.append({"tick": self.tick, "from": agent_id, "text": msg})
            self.chat_log = self.chat_log[-30:]
            ag.last_result = msg
            self.last_event = msg
            return True, msg

        if act == "explore":
            if ag.energy < 3:
                ag.failed_count += 1
                return False, "Too exhausted to explore (<3 energy). Rest first."
            # Pick nearest unexplored cell
            unexplored = [
                (x, y)
                for x in range(self.width)
                for y in range(self.height)
                if (x, y) not in ag.explored
            ]
            if not unexplored:
                return True, f"{agent_id} already explored 100% of the map."
            unexplored.sort(key=lambda p: abs(p[0] - ag.x) + abs(p[1] - ag.y))
            tx, ty = unexplored[0]
            steps = self._move_toward(ag, tx, ty, max_steps=3)
            night_tax = 2 if self.day_phase == "night" else 0
            cost = max(2, steps * 2 + night_tax)
            ag.energy = max(0, ag.energy - cost)
            found = self._reveal_around(ag, radius=self.vision_radius)
            here_now = self.node_at(ag.x, ag.y)
            if here_now and here_now.kind == "tower":
                found.extend(self._reveal_around(ag, radius=4))
            tile_note = self._check_tile_triggers(ag)
            msg = f"{agent_id} explored to ({ag.x},{ag.y})" + (f" and discovered {', '.join(found)}!" if found else ".") + tile_note
            ag.last_result = msg
            self.last_event = msg
            return True, msg

        if act == "move_to":
            if ag.energy < 3:
                ag.failed_count += 1
                return False, "Too exhausted to move (<3 energy). Rest first."
            t_low = target.lower()
            if t_low not in ag.known_nodes:
                ag.failed_count += 1
                return False, f"Node '{target}' is unknown in Fog of War. Explore first."
            tx, ty = ag.known_nodes[t_low]
            if (ag.x, ag.y) == (tx, ty):
                ag.failed_count += 1
                return (
                    False,
                    f"Already at {t_low} ({tx},{ty})! Do NOT call move_to({t_low}) again — use rest, gather, craft, repair, or build.",
                )
            steps = self._move_toward(ag, tx, ty, max_steps=3)
            night_tax = 2 if self.day_phase == "night" else 0
            cost = max(1, steps * 2 + night_tax) if steps > 0 else 1
            ag.energy = max(0, ag.energy - cost)
            found = self._reveal_around(ag, radius=self.vision_radius)
            here_now = self.node_at(ag.x, ag.y)
            if here_now and here_now.kind == "tower":
                found.extend(self._reveal_around(ag, radius=4))
            tile_note = self._check_tile_triggers(ag)
            arrived = (ag.x, ag.y) == (tx, ty)
            msg = (
                f"{agent_id} arrived at {t_low} ({tx},{ty})."
                if arrived
                else f"{agent_id} moved toward {t_low} -> ({ag.x},{ag.y})."
            )
            if found:
                msg += f" Found: {', '.join(found)}."
            msg += tile_note
            ag.last_result = msg
            self.last_event = msg
            return True, msg

        if ag.energy < 7:
            ag.failed_count += 1
            return False, "Not enough energy (<7). Must rest first."

        if act == "gather":
            here = self.node_at(ag.x, ag.y)
            if here is None or not here.resource:
                ag.failed_count += 1
                return False, "No resource node at current tile."
            if here.stock <= 0:
                ag.failed_count += 1
                return False, f"Node {here.id} is depleted!"
            if here.kind == "water":
                here.stock -= 1
                ag.hp = min(ag.max_hp, ag.hp + 12)
                ag.morale = min(ag.max_morale, ag.morale + 10)
                ag.energy = min(ag.max_energy, ag.energy + 8)
                msg = f"{agent_id} drank fresh spring water (+12 HP, +10 morale, +8 energy)."
                ag.last_result = msg
                self.last_event = msg
                return True, msg
            bonus = 1 if ag.inventory.get("pickaxe", 0) > 0 else 0
            if ag.morale < 30:
                bonus = 0
            amount = min(here.stock, 2 + bonus)
            here.stock -= amount
            ag.inventory[here.resource] = ag.inventory.get(here.resource, 0) + amount
            ag.gathered_total += amount
            if ag.inventory.get("pickaxe", 0) > 0:
                ag.pickaxe_durability = max(0, ag.pickaxe_durability - 1)
                if ag.pickaxe_durability == 0:
                    ag.inventory["pickaxe"] = 0
            ag.energy = max(0, ag.energy - (8 if self.day_phase == "night" else 7))
            msg = f"{agent_id} gathered +{amount} {here.resource} at {here.id} (left={here.stock})."
            ag.last_result = msg
            self.last_event = msg
            return True, msg

        if act == "craft":
            here = self.node_at(ag.x, ag.y)
            if target.lower() != "pickaxe":
                return False, "Only 'pickaxe' can be crafted."
            if here is None or here.kind not in ("camp", "site"):
                return False, "Must be at camp or site to craft."
            if ag.inventory.get("pickaxe", 0) > 0:
                return False, "Already own a pickaxe."
            if ag.inventory.get("wood", 0) < 2 or ag.inventory.get("stone", 0) < 1:
                return False, "Need 2 wood + 1 stone for pickaxe."
            ag.inventory["wood"] -= 2
            ag.inventory["stone"] -= 1
            ag.inventory["pickaxe"] = 1
            ag.pickaxe_durability = 6
            ag.energy = max(0, ag.energy - 7)
            msg = f"{agent_id} crafted a pickaxe (durability=6)!"
            ag.last_result = msg
            self.last_event = msg
            return True, msg

        if act == "repair":
            here = self.node_at(ag.x, ag.y)
            if here is None or here.id != ag.site_id:
                ag.failed_count += 1
                return False, f"Must be at {ag.site_id} to repair."
            if ag.inventory.get("wood", 0) < 1:
                ag.failed_count += 1
                return False, "Need 1 wood to repair house."
            ag.inventory["wood"] -= 1
            self.house_integrity = min(100, self.house_integrity + 30)
            ag.repaired_total += 1
            ag.energy = max(0, ag.energy - 6)
            msg = f"{agent_id} repaired house integrity -> {self.house_integrity}%."
            ag.last_result = msg
            self.last_event = msg
            return True, msg

        if act == "build":
            here = self.node_at(ag.x, ag.y)
            if here is None or here.id != ag.site_id:
                ag.failed_count += 1
                return False, f"Must be at {ag.site_id} to build."
            if self.house_integrity < 60:
                ag.failed_count += 1
                return False, f"House integrity too low ({self.house_integrity}% < 60%). Repair first!"
            st = self.next_stage_for(agent_id)
            if st is None:
                if self.mode == "free_life":
                    ag.failed_count += 1
                    return False, "Shelter is already 4/4! Do NOT call build again — explore, gather, repair, craft, or socialize."
                self.goal_done = True
                return True, "House already complete!"
            missing = self.missing_for(agent_id)
            if missing:
                ag.failed_count += 1
                return False, f"Cannot build {st['name']}; missing {missing}."
            cost = st["cost"]
            assert isinstance(cost, dict)
            for k, v in cost.items():
                ag.inventory[str(k)] -= int(v)
            if self.mode == "rivals" and self.num_agents > 1:
                ag.stage_idx += 1
                stage_now = ag.stage_idx
            else:
                self.shared_stage_idx += 1
                stage_now = self.shared_stage_idx
            ag.built_total += 1
            ag.energy = max(0, ag.energy - 9)
            if stage_now >= len(HOUSE_STAGES):
                if self.mode == "free_life":
                    msg = f"{agent_id} completed shelter (4/4) '{st['name']}'! Thriving in Free Life."
                else:
                    self.goal_done = True
                    self.winner = agent_id
                    msg = f"{agent_id} completed stage 4/4 '{st['name']}'! Goal achieved!"
            else:
                msg = f"{agent_id} built stage {stage_now}/4: {st['name']}!"
            ag.last_result = msg
            self.last_event = msg
            return True, msg

        ag.failed_count += 1
        return False, f"Unknown action '{action}'."

    def _move_toward(self, ag: AgentWorldState, tx: int, ty: int, *, max_steps: int = 3) -> int:
        moved = 0
        for _ in range(max_steps):
            if ag.x == tx and ag.y == ty:
                break
            if ag.x != tx:
                ag.x += 1 if tx > ag.x else -1
            elif ag.y != ty:
                ag.y += 1 if ty > ag.y else -1
            moved += 1
        return moved

    def _check_tile_triggers(self, ag: AgentWorldState) -> str:
        pos = (ag.x, ag.y)
        if pos in self.crates:
            loot = self.crates.pop(pos)
            for k, v in loot.items():
                ag.inventory[k] = ag.inventory.get(k, 0) + v
            ag.morale = min(ag.max_morale, ag.morale + 10)
            ag.crates_found += 1
            return f" Found supply crate (+{loot['wood']}w +{loot['stone']}s +{loot['iron']}i, +10 morale)!"
        if pos in self.hazards:
            ag.energy = max(0, ag.energy - 10)
            ag.hp = max(10, ag.hp - 8)
            ag.morale = max(0, ag.morale - 6)
            return " Stepped into hazard (-10 energy, -8 hp, -6 morale)!"
        return ""

    def tick_environment(self) -> None:
        """Advance dynamic weather, night hazards, and round deadline."""
        if self.tick > 0 and self.tick % 12 == 0:
            roll = self.rng.random()
            if roll < 0.25:
                self.weather = "storm"
            elif roll < 0.50:
                self.weather = "rain"
            else:
                self.weather = "clear"

        for ag in self.agents.values():
            here = self.node_at(ag.x, ag.y)
            sheltered = here is not None and (
                here.kind == "camp" or (here.kind == "site" and self.shared_stage_idx >= 3)
            )
            if self.weather == "storm" and not sheltered:
                ag.hp = max(10, ag.hp - 4)
                ag.morale = max(0, ag.morale - 4)
            elif self.day_phase == "night" and not sheltered:
                ag.morale = max(0, ag.morale - 2)

        if self.weather == "storm" and self.shared_stage_idx > 0:
            self.house_integrity = max(20, self.house_integrity - 4)

        if self.mode == "free_life" and self.tick > 0 and self.tick % 18 == 0:
            for node in self.nodes.values():
                if node.max_stock > 0 and node.stock > 0:
                    node.stock = min(node.max_stock, node.stock + 3)

        if self.tick >= self.max_ticks and not self.goal_done:
            self.timed_out = True
            self.last_event = (
                f"Free Life season ended ({self.max_ticks} ticks)."
                if self.mode == "free_life"
                else f"Deadline reached ({self.max_ticks} ticks)! Mission timed out."
            )

    def is_done(self) -> bool:
        return self.goal_done or self.timed_out

    def episode_metrics(self, agent_id: str) -> dict[str, object]:
        ag = self.agents[agent_id]
        stage = self.stage_for(agent_id)
        if self.mode == "free_life":
            won = ag.hp >= 40 and ag.morale >= 25 and (stage >= 1 or len(ag.explored) >= 40)
            score = (
                self.tick * 0.45
                + stage * 22.0
                + (len(ag.explored) / (self.width * self.height)) * 40.0
                + (ag.hp * 0.2)
                + (ag.morale * 0.15)
                - ag.failed_count * 4.0
            )
        else:
            won = self.goal_done and (self.winner == agent_id or self.mode != "rivals")
            score = (
                (100.0 if won else stage * 20.0)
                - self.tick * 0.65
                - ag.failed_count * 4.0
                + (ag.hp * 0.15)
                + (ag.morale * 0.1)
                + (self.house_integrity * 0.1)
            )
        return {
            "agent_id": agent_id,
            "mode": self.mode,
            "won": won,
            "timed_out": self.timed_out,
            "ticks": self.tick,
            "stage": stage,
            "hp": ag.hp,
            "morale": ag.morale,
            "house_integrity": self.house_integrity,
            "failed_count": ag.failed_count,
            "score": round(score, 2),
        }

    def inject_event(self, kind: str) -> str:
        if kind == "storm":
            self.weather = "storm"
            self.house_integrity = max(25, self.house_integrity - 15)
            for ag in self.agents.values():
                ag.energy = max(5, ag.energy - 20)
                ag.morale = max(0, ag.morale - 10)
            if self.mode != "rivals" and self.shared_stage_idx > 0 and self.rng.random() < 0.35:
                self.shared_stage_idx -= 1
                self.last_event = "Severe storm hit! -20 energy, -15% integrity, 1 stage damaged."
            else:
                self.last_event = f"Sudden storm hit! -20 energy, house integrity={self.house_integrity}%."
        elif kind == "supply_drop":
            for ag in self.agents.values():
                ag.inventory["wood"] += 2
                ag.inventory["stone"] += 2
                ag.inventory["iron"] += 1
            self.last_event = "Supply crate dropped for all agents (+2 wood, +2 stone, +1 iron)."
        elif kind == "replenish":
            for node in self.nodes.values():
                if node.max_stock > 0:
                    node.stock = min(node.max_stock, node.stock + 6)
            self.weather = "clear"
            self.last_event = "Resources partially replenished and weather cleared."
        else:
            self.last_event = f"Event: {kind}"
        return self.last_event

    def to_dict(self, *, view_as: str = "all") -> dict[str, object]:
        viewer = self.agents.get(view_as) if view_as != "all" else None
        nodes_out = []
        for nid, n in self.nodes.items():
            visible = viewer is None or not self.fog_of_war or nid in viewer.known_nodes
            if visible:
                nodes_out.append(
                    {
                        "id": n.id,
                        "kind": n.kind,
                        "resource": n.resource,
                        "x": n.x,
                        "y": n.y,
                        "stock": n.stock,
                        "max_stock": n.max_stock,
                        "owner": n.owner,
                    }
                )
        agents_out = []
        for aid, ag in self.agents.items():
            visible = (
                viewer is None
                or aid == viewer.agent_id
                or not self.fog_of_war
                or (ag.x, ag.y) in viewer.explored
            )
            agents_out.append(
                {
                    "agent_id": aid,
                    "persona": ag.persona,
                    "color": ag.color,
                    "x": ag.x,
                    "y": ag.y,
                    "visible": visible,
                    "energy": ag.energy,
                    "max_energy": ag.max_energy,
                    "hp": ag.hp,
                    "morale": ag.morale,
                    "pickaxe_durability": ag.pickaxe_durability,
                    "inventory": dict(ag.inventory),
                    "stage_idx": self.stage_for(aid),
                    "explored_pct": int((len(ag.explored) / (self.width * self.height)) * 100),
                    "stats": {
                        "gathered": ag.gathered_total,
                        "built": ag.built_total,
                        "repaired": ag.repaired_total,
                        "helped": ag.helped_total,
                        "took": ag.took_total,
                        "crates": ag.crates_found,
                        "known_nodes": len(ag.known_nodes),
                    },
                    "last_thought": ag.last_thought,
                    "last_action": ag.last_action,
                    "last_result": ag.last_result,
                }
            )
        explored_cells = (
            [[x, y] for (x, y) in sorted(viewer.explored)]
            if (viewer is not None and self.fog_of_war)
            else None
        )
        explored_by_agent = {
            aid: [[x, y] for (x, y) in sorted(ag.explored)]
            for aid, ag in self.agents.items()
        }
        progress = int((self.house_stage_idx / len(HOUSE_STAGES)) * 100)
        return {
            "width": self.width,
            "height": self.height,
            "mode": self.mode,
            "num_agents": self.num_agents,
            "fog_of_war": self.fog_of_war,
            "view_as": view_as,
            "seed": self.seed,
            "tick": self.tick,
            "max_ticks": self.max_ticks,
            "timed_out": self.timed_out,
            "day_phase": self.day_phase,
            "weather": self.weather,
            "house_integrity": self.house_integrity,
            "hazards": [
                [hx, hy]
                for (hx, hy) in sorted(self.hazards)
                if viewer is None or not self.fog_of_war or (hx, hy) in viewer.explored
            ],
            "crates": [
                [cx, cy]
                for (cx, cy) in sorted(self.crates.keys())
                if viewer is None or not self.fog_of_war or (cx, cy) in viewer.explored
            ],
            "nodes": nodes_out,
            "agents": agents_out,
            "explored_cells": explored_cells,
            "explored_by_agent": explored_by_agent,
            "house_stage_idx": self.house_stage_idx,
            "house_stages_total": len(HOUSE_STAGES),
            "house_stages": HOUSE_STAGES,
            "progress_pct": progress,
            "main_goal": self.main_goal,
            "goal_done": self.goal_done,
            "winner": self.winner,
            "last_event": self.last_event,
            "chat_log": self.chat_log[-12:],
        }


def _is_duplicate_say(chat_log: list[dict[str, object]], agent_id: str, text: str) -> bool:
    """Suppress repetitive chat spam when an agent repeats the same phrasing."""
    new_words = {w.strip(".,!?;:«»\"'").lower() for w in text.split() if len(w) > 2}
    if not new_words:
        return True
    recent = [str(c.get("text", "")) for c in chat_log if c.get("from") == agent_id][-4:]
    for prev in recent:
        if prev.strip().lower() == text.strip().lower():
            return True
        prev_words = {w.strip(".,!?;:«»\"'").lower() for w in prev.split() if len(w) > 2}
        if prev_words and len(new_words & prev_words) / max(len(new_words), len(prev_words)) >= 0.65:
            return True
    return False


def _offline_world_planner(obs: dict[str, object], agent: ProactiveAgent) -> tuple[str, str, str]:
    """Deterministic fallback planner respecting Fog of War, reserve, and multiplayer."""
    if obs.get("goal_done"):
        return "Goal already complete.", "rest", ""

    self_info = obs["self"]
    assert isinstance(self_info, dict)
    energy = int(self_info["energy"])  # type: ignore[arg-type]
    hp = int(self_info.get("hp", 100))  # type: ignore[arg-type]
    morale = int(self_info.get("morale", 85))  # type: ignore[arg-type]
    reserve = agent.self_config.energy_reserve
    if energy < reserve or hp < 35 or morale < 30:
        return f"Need recovery (energy={energy}, hp={hp}, morale={morale}); resting.", "rest", ""

    known = obs["known_nodes"]
    assert isinstance(known, dict)
    at_node = self_info.get("at_node")
    site_id = str(self_info["site_id"])
    inv = self_info.get("inventory", {})
    assert isinstance(inv, dict)
    if int(obs.get("house_integrity", 100)) < 60 and int(inv.get("wood", 0)) >= 1:  # type: ignore[arg-type]
        if at_node != site_id:
            return f"House integrity low; moving to {site_id} to repair.", "move_to", site_id
        return "Repairing storm damage on house.", "repair", ""
    missing = obs.get("missing_for_next", {})
    assert isinstance(missing, dict)
    mode = str(obs.get("mode", "coop"))
    tick = int(obs.get("tick", 0))  # type: ignore[arg-type]

    # In Free Life, agent picks its own self_goal from internal drives
    if mode == "free_life":
        dom_drive, _ = agent.drives.dominant()
        drive_goals = {
            "survival": "Survive storms & keep HP/energy high",
            "curiosity": "Explore the unknown island",
            "safety": "Build a safe shelter against nights",
            "mastery": "Craft a pickaxe & build reserves",
            "social": "Connect & coordinate with other survivors",
        }
        chosen_goal = drive_goals.get(dom_drive, "Explore and adapt")
        if chosen_goal != agent.self_goal:
            if agent.self_goal:
                agent.completed_self_goals += 1
            agent.self_goal = chosen_goal

        if dom_drive == "curiosity" and int(obs.get("explored_pct", 0)) < 75:  # type: ignore[arg-type]
            return "No fixed goal; following curiosity to explore the island.", "explore", ""
        if dom_drive == "mastery" and int(inv.get("pickaxe", 0)) == 0 and int(inv.get("wood", 0)) >= 2 and int(inv.get("stone", 0)) >= 1:  # type: ignore[arg-type]
            if at_node not in ("camp", site_id):
                return "Heading to camp to craft a pickaxe.", "move_to", "camp"
            return "Crafting a pickaxe for mastery.", "craft", "pickaxe"

    # Share discoveries occasionally in coop/mixed
    if mode != "rivals" and tick % 5 == 1 and len(known) >= 3 and agent.persona != "opportunist":
        return "Sharing my discovered resource coordinates with teammates.", "say", "Sharing map discoveries!"

    if not missing:
        if at_node != site_id:
            return f"Have all materials for next stage; heading to {site_id}.", "move_to", site_id
        return "At site with required materials; building next house stage.", "build", ""

    # In coop/mixed, if a peer is right next to us and needs something we have surplus of, share it
    if mode != "rivals" and agent.persona == "collaborator":
        peers = obs.get("visible_peers", [])
        if isinstance(peers, list):
            for p in peers:
                if isinstance(p, dict) and int(p.get("dist", 99)) <= 1:  # type: ignore[arg-type]
                    inv = self_info.get("inventory", {})
                    if isinstance(inv, dict) and int(inv.get("wood", 0)) >= 4 and int(p["inventory"].get("wood", 0)) == 0:  # type: ignore[arg-type]
                        return f"Sharing surplus wood with {p['agent_id']}.", "give", f"{p['agent_id']}:wood:2"

    # Find a known node with stock for needed resource
    needed_order = ["iron", "stone", "wood"]
    for res in needed_order:
        if int(missing.get(res, 0)) <= 0:  # type: ignore[arg-type]
            continue
        candidates = [
            nid
            for nid, info in known.items()
            if isinstance(info, dict) and info.get("resource") == res and int(info.get("stock", 0)) > 0  # type: ignore[arg-type]
        ]
        if candidates:
            # Prefer nearest known node
            ax, ay = int(self_info["x"]), int(self_info["y"])  # type: ignore[arg-type]
            candidates.sort(key=lambda nid: abs(int(known[nid]["x"]) - ax) + abs(int(known[nid]["y"]) - ay))  # type: ignore[index]
            best = candidates[0]
            if at_node == best:
                return f"Gathering {res} at {best}.", "gather", ""
            return f"Need {res}; moving to known node {best}.", "move_to", best

    # Resource not yet discovered in Fog of War -> explore!
    return "Needed resource node not yet discovered in Fog of War; exploring.", "explore", ""


class AutonomousWorldRunner:
    """Runs 1-3 self-improving ProactiveAgent(SasoriCore) instances in MiniWorld."""

    def __init__(
        self,
        world_dir: Path,
        *,
        use_openrouter: bool = True,
        mode: WorldMode = "coop",
        num_agents: int = 2,
        fog_of_war: bool = True,
        main_goal: str | None = None,
        agent_configs: list[dict[str, str]] | None = None,
        seed: int | None = None,
    ) -> None:
        self.world_dir = world_dir
        self.client: OpenRouterClient | None = None
        if use_openrouter and os.environ.get("OPENROUTER_API_KEY", "").strip():
            self.client = OpenRouterClient()

        self.world = MiniWorld(
            mode=mode,
            num_agents=num_agents,
            fog_of_war=fog_of_war,
            main_goal=main_goal,
            agent_configs=agent_configs,
            seed=seed,
        )
        self.agents: list[ProactiveAgent] = []
        self._init_agents()

        self.history: list[dict[str, object]] = []
        self.episodes_history: list[dict[str, object]] = []
        self.episode_reflected: bool = False
        self.auto_running: bool = False

    def _init_agents(self) -> None:
        for ag in self.agents:
            ag.close()
        self.agents = []
        for idx in range(self.world.num_agents):
            aid, default_persona, _ = AGENT_PRESETS[idx]
            cfg = self.world.agent_configs[idx] if idx < len(self.world.agent_configs) else {}
            persona = str(cfg.get("persona") or default_persona).strip() or default_persona
            p_goal = str(cfg.get("personal_goal") or "").strip()
            self.agents.append(
                ProactiveAgent(
                    aid,
                    self.world_dir / "agents" / aid.lower(),
                    persona=persona,
                    personal_goal=p_goal,
                    client=self.client,
                )
            )

    @property
    def core(self) -> SasoriCore:
        """Primary SasoriCore reference for server telemetry compatibility."""
        return self.agents[0].core

    def close(self) -> None:
        for ag in self.agents:
            ag.close()

    def reset(
        self,
        *,
        main_goal: str | None = None,
        mode: WorldMode | None = None,
        num_agents: int | None = None,
        fog_of_war: bool | None = None,
        seed: int | None = None,
        agent_configs: list[dict[str, str]] | None = None,
    ) -> dict[str, object]:
        self.auto_running = False
        new_mode = mode or self.world.mode
        new_n = num_agents if num_agents is not None else self.world.num_agents
        new_fog = fog_of_war if fog_of_war is not None else self.world.fog_of_war
        new_cfgs = agent_configs if agent_configs is not None else self.world.agent_configs
        self.world = MiniWorld(
            mode=new_mode,
            num_agents=new_n,
            fog_of_war=new_fog,
            seed=seed,
            main_goal=main_goal,
            agent_configs=new_cfgs,
        )
        if len(self.agents) != self.world.num_agents or agent_configs is not None:
            self._init_agents()
        else:
            for ag in self.agents:
                ag.used_rule_ids.clear()
                ag.failed_actions = 0
                ag.exhausted_count = 0
                ag.recent_actions.clear()
                ag.recent_says.clear()
        self.history.clear()
        self.episode_reflected = False
        return self.snapshot()

    async def step(self) -> dict[str, object]:
        if self.world.is_done():
            if not self.episode_reflected:
                self._finish_episode()
            return {"tick": self.world.tick, "steps": [], "done": True}

        self.world.tick += 1
        self.world.tick_environment()
        step_results = []
        for ag in self.agents:
            if self.world.is_done():
                break
            res = await ag.step(self.world, fallback_planner=_offline_world_planner)
            w_ag = self.world.agents[ag.agent_id]
            w_ag.last_thought = str(res["thought"])
            w_ag.last_action = f"{res['action']}({res['arg']})" if res["arg"] else str(res["action"])
            w_ag.last_result = str(res["result"])
            say_msg = str(res.get("say") or "").strip()
            if say_msg and res["action"] != "say" and not _is_duplicate_say(self.world.chat_log, ag.agent_id, say_msg):
                self.world.chat_log.append(
                    {"tick": self.world.tick, "from": ag.agent_id, "text": say_msg}
                )
                self.world.chat_log = self.world.chat_log[-30:]
            # Update trustbook on peer interactions
            if res["action"] in ("give", "heal") and res["ok"]:
                peer_id = str(res["arg"]).split(":")[0].strip()
                if peer_id in self.world.agents:
                    for other in self.agents:
                        if other.agent_id == peer_id:
                            other.trustbook.record_positive(ag.agent_id, f"Positive: {res['action']}({res['arg']})")
            elif res["action"] == "take" and res["ok"]:
                peer_id = str(res["arg"]).split(":")[0].strip()
                if peer_id in self.world.agents:
                    for other in self.agents:
                        if other.agent_id == peer_id:
                            other.trustbook.record_negative(ag.agent_id, f"Seized resource: {res['arg']}")
            step_results.append(res)
            self.history.append({"tick": self.world.tick, **res})
        self.history = self.history[-60:]

        if self.world.is_done() and not self.episode_reflected:
            self._finish_episode()

        return {
            "tick": self.world.tick,
            "steps": step_results,
            "done": self.world.is_done(),
        }

    async def post_user_chat(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        self.world.chat_log.append({"tick": self.world.tick, "from": "User", "text": cleaned})
        self.world.chat_log = self.world.chat_log[-30:]

        for ag in self.agents:
            ag.pending_user_message = cleaned
            await ag.core.handle_perceived(
                PerceivedInput(
                    episode_id=f"user_chat_{self.world.tick}",
                    text=f"[User in world chat]: {cleaned}",
                    person=True,
                    addressed=True,
                    urgency=0.6,
                )
            )

    def _finish_episode(self) -> list[dict[str, object]]:
        self.episode_reflected = True
        reflections = [ag.reflect_episode(self.world) for ag in self.agents]
        avg_score = round(
            sum(float(r.get("score", 0.0)) for r in reflections) / max(1, len(reflections)),  # type: ignore[arg-type]
            1,
        )
        self.episodes_history.append(
            {
                "episode": len(self.episodes_history) + 1,
                "mode": self.world.mode,
                "seed": self.world.seed,
                "ticks": self.world.tick,
                "won": self.world.goal_done,
                "avg_score": avg_score,
                "winner": self.world.winner,
                "reflections": reflections,
            }
        )
        self.episodes_history = self.episodes_history[-20:]
        return reflections

    async def auto_train(
        self, episodes: int = 3, max_ticks: int = 90, *, fixed_seed: bool = True
    ) -> dict[str, object]:
        """Run N autonomous episodes back-to-back (default fixed seed for fair A/B self-improvement)."""
        n = max(1, min(6, episodes))
        base_seed = self.world.seed if fixed_seed else None
        for _ in range(n):
            self.reset(seed=base_seed)
            for _t in range(max_ticks):
                res = await self.step()
                if res["done"]:
                    break
            if not self.episode_reflected:
                self._finish_episode()
        return self.snapshot()

    def snapshot(self, *, view_as: str = "all") -> dict[str, object]:
        state = self.world.to_dict(view_as=view_as)
        state["history"] = self.history[-16:]
        state["episodes_history"] = self.episodes_history[-8:]
        state["agents_brain"] = [
            {
                "agent_id": ag.agent_id,
                "persona": ag.persona,
                "personal_goal": ag.personal_goal,
                "self_goal": ag.self_goal,
                "completed_self_goals": ag.completed_self_goals,
                "drives": ag.drives.to_dict(),
                "self_config": ag.self_config.to_dict(),
                "playbook": ag.playbook.to_list()[:8],
                "trustbook": ag.trustbook.to_dict(),
                "native_tools_count": len(ag.native_tools()),
            }
            for ag in self.agents
        ]
        state["auto_running"] = self.auto_running
        state["llm_enabled"] = self.client is not None
        return state


class WorldSession:
    """One independent Mini-World session that runs autonomously in a background thread."""

    def __init__(
        self,
        session_id: str,
        name: str,
        session_dir: Path,
        *,
        use_openrouter: bool = True,
        mode: WorldMode = "coop",
        num_agents: int = 2,
        fog_of_war: bool = True,
        main_goal: str | None = None,
        agent_configs: list[dict[str, str]] | None = None,
        step_interval_s: float = 1.1,
    ) -> None:
        self.session_id = session_id
        self.name = name
        self.created_at = time.time()
        self.step_interval_s = step_interval_s
        self.runner = AutonomousWorldRunner(
            session_dir,
            use_openrouter=use_openrouter,
            mode=mode,
            num_agents=num_agents,
            fog_of_war=fog_of_war,
            main_goal=main_goal,
            agent_configs=agent_configs,
        )
        self.lock = threading.Lock()
        self.status: Literal["idle", "running", "paused", "done"] = "idle"
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self.lock:
            if self.runner.world.is_done():
                self.status = "done"
                return
            if self._thread is not None and self._thread.is_alive():
                self.status = "running"
                return
            self._stop_event.clear()
            self.status = "running"
            self.runner.auto_running = True
            self._thread = threading.Thread(
                target=self._run_loop,
                name=f"sasori-world-{self.session_id}",
                daemon=True,
            )
            self._thread.start()

    def pause(self) -> None:
        self._stop_event.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)
        with self.lock:
            self.runner.auto_running = False
            if self.runner.world.is_done():
                self.status = "done"
            elif self.status == "running":
                self.status = "paused"

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        try:
            while not self._stop_event.is_set():
                with self.lock:
                    if self.runner.world.is_done():
                        self.status = "done"
                        self.runner.auto_running = False
                        break
                    res = loop.run_until_complete(self.runner.step())
                    if res.get("done"):
                        self.status = "done"
                        self.runner.auto_running = False
                        break
                self._stop_event.wait(self.step_interval_s)
        finally:
            loop.close()

    def step_once(self) -> dict[str, object]:
        with self.lock:
            res = asyncio.run(self.runner.step())
            if res.get("done"):
                self.status = "done"
                self.runner.auto_running = False
            return res

    def reset(
        self,
        *,
        main_goal: str | None = None,
        mode: WorldMode | None = None,
        num_agents: int | None = None,
        fog_of_war: bool | None = None,
        agent_configs: list[dict[str, str]] | None = None,
    ) -> dict[str, object]:
        self.pause()
        with self.lock:
            snap = self.runner.reset(
                main_goal=main_goal,
                mode=mode,
                num_agents=num_agents,
                fog_of_war=fog_of_war,
                agent_configs=agent_configs,
            )
            self.status = "idle"
        return self._decorate(snap)

    def snapshot(self, *, view_as: str = "all") -> dict[str, object]:
        with self.lock:
            snap = self.runner.snapshot(view_as=view_as)
            return self._decorate(snap)

    def _decorate(self, snap: dict[str, object]) -> dict[str, object]:
        snap["session_id"] = self.session_id
        snap["session_name"] = self.name
        snap["session_status"] = self.status
        return snap

    def summary(self) -> dict[str, object]:
        with self.lock:
            w = self.runner.world
            return {
                "session_id": self.session_id,
                "name": self.name,
                "status": self.status,
                "mode": w.mode,
                "num_agents": w.num_agents,
                "tick": w.tick,
                "max_ticks": w.max_ticks,
                "progress_pct": int((w.house_stage_idx / len(HOUSE_STAGES)) * 100),
                "goal_done": w.goal_done,
                "timed_out": w.timed_out,
                "created_at": self.created_at,
            }

    def close(self) -> None:
        self.pause()
        with self.lock:
            self.runner.close()


class WorldSessionManager:
    """Manages multiple independent background Mini-World sessions."""

    def __init__(self, root_dir: Path, *, use_openrouter: bool = True) -> None:
        self.root_dir = root_dir
        self.use_openrouter = use_openrouter
        self._lock = threading.Lock()
        self._counter = 0
        self.sessions: dict[str, WorldSession] = {}
        self.active_session_id: str = ""
        self.create_session(name="Session #1", mode="free_life", num_agents=2, fog_of_war=True)

    def create_session(
        self,
        *,
        name: str | None = None,
        mode: WorldMode = "free_life",
        num_agents: int = 2,
        fog_of_war: bool = True,
        main_goal: str | None = None,
        agent_configs: list[dict[str, str]] | None = None,
        auto_start: bool = False,
        step_interval_s: float = 1.1,
    ) -> WorldSession:
        with self._lock:
            self._counter += 1
            sid = f"s-{self._counter}"
            label = (name or "").strip() or f"Session #{self._counter}"
            sess = WorldSession(
                sid,
                label,
                self.root_dir / "sessions" / sid,
                use_openrouter=self.use_openrouter,
                mode=mode,
                num_agents=num_agents,
                fog_of_war=fog_of_war,
                main_goal=main_goal,
                agent_configs=agent_configs,
                step_interval_s=step_interval_s,
            )
            self.sessions[sid] = sess
            self.active_session_id = sid
        if auto_start:
            sess.start()
        return sess

    def get(self, session_id: str | None = None) -> WorldSession:
        with self._lock:
            if session_id and session_id in self.sessions:
                return self.sessions[session_id]
            if self.active_session_id in self.sessions:
                return self.sessions[self.active_session_id]
            first = next(iter(self.sessions.values()))
            self.active_session_id = first.session_id
            return first

    def list_sessions(self) -> list[dict[str, object]]:
        with self._lock:
            sessions = list(self.sessions.values())
        return [s.summary() for s in sessions]

    def delete_session(self, session_id: str) -> bool:
        with self._lock:
            if session_id not in self.sessions or len(self.sessions) <= 1:
                return False
            sess = self.sessions.pop(session_id)
            if self.active_session_id == session_id:
                self.active_session_id = next(iter(self.sessions.keys()))
        sess.close()
        return True

    def close_all(self) -> None:
        with self._lock:
            sessions = list(self.sessions.values())
            self.sessions.clear()
        for sess in sessions:
            sess.close()
