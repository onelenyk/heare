"""Context Activation Graph: Personalized PageRank, Fan Effect, Hebbian Learning & Pruning (Pure Core)."""

from __future__ import annotations

import math
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from sasori.core.ports import StateStorePort
from sasori.core.state import atomic_write_json, read_json_safe

VALID_NODE_KINDS: frozenset[str] = frozenset({"tool", "file", "task", "fact", "concept"})
_TOKEN_RE = re.compile(r"[a-zA-Z0-9_./-]{3,}")
_STOPWORDS: frozenset[str] = frozenset({
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "into",
    "have",
    "will",
    "your",
    "not",
    "are",
    "was",
    "were",
    "can",
    "all",
    "any",
    "use",
    "now",
    "new",
})

DEFAULT_GAMMA = 0.55
DEFAULT_PPR_STEPS = 4
DEFAULT_HEBBIAN_LR = 0.18
DEFAULT_HALF_LIFE_S = 3 * 24 * 3600.0
DEFAULT_PRUNE_THRESHOLD = 0.05
MAX_EDGES_PER_NODE = 16


def _clamp_weight(val: float) -> float:
    return round(max(0.005, min(1.0, val)), 4)


@dataclass
class GraphNode:
    """One typed entity in the agent's associative context graph."""

    id: str
    kind: str  # tool | file | task | fact | concept
    label: str
    summary: str = ""
    pinned: bool = False
    last_seen_ts: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        if self.kind not in VALID_NODE_KINDS:
            self.kind = "concept"
        self.label = self.label.strip()[:120]
        self.summary = self.summary.strip()[:240]

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> GraphNode:
        raw_ts = data.get("last_seen_ts", time.time())
        ts = float(raw_ts) if isinstance(raw_ts, (int, float)) else time.time()
        return cls(
            id=str(data.get("id", "")).strip(),
            kind=str(data.get("kind", "concept")),
            label=str(data.get("label", "")),
            summary=str(data.get("summary", "")),
            pinned=bool(data.get("pinned", False)),
            last_seen_ts=ts,
        )


@dataclass
class GraphEdge:
    """Directed weighted associative link between two GraphNodes."""

    src: str
    dst: str
    relation: str = "relates_to"
    weight: float = 0.5
    last_activated_ts: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        self.weight = _clamp_weight(self.weight)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> GraphEdge:
        raw_w = data.get("weight", 0.5)
        raw_ts = data.get("last_activated_ts", time.time())
        return cls(
            src=str(data.get("src", "")).strip(),
            dst=str(data.get("dst", "")).strip(),
            relation=str(data.get("relation", "relates_to")),
            weight=float(raw_w) if isinstance(raw_w, (int, float)) else 0.5,
            last_activated_ts=float(raw_ts) if isinstance(raw_ts, (int, float)) else time.time(),
        )


@dataclass(frozen=True)
class ContextSlice:
    """Result of spreading activation: top context nodes and dynamically activated tools."""

    anchors: dict[str, float]
    top_nodes: list[tuple[GraphNode, float]]
    top_tools: list[tuple[str, float]]
    scores: dict[str, float]


@dataclass(frozen=True)
class PruneStats:
    """Summary of one synaptic pruning pass during STILLNESS."""

    edges_before: int
    edges_after: int
    edges_pruned: int
    nodes_removed: int


class ContextGraph:
    """Associative context & tool activation graph with Personalized PageRank and synaptic pruning."""

    def __init__(
        self,
        agent_id: str,
        path: Path,
        *,
        state_store: StateStorePort | None = None,
    ) -> None:
        self.agent_id = agent_id
        self.path = path
        self._state_store = state_store
        safe_id = re.sub(r"[^a-zA-Z0-9_.-]", "_", agent_id).strip("_") or "agent"
        self._store_key = f"context_graph_{safe_id}.json"
        self.nodes: dict[str, GraphNode] = {}
        # Adjacency: src -> {dst: GraphEdge}
        self._adj: dict[str, dict[str, GraphEdge]] = {}
        self.last_top_nodes: list[dict[str, object]] = []
        self.last_top_tools: list[dict[str, object]] = []
        self.last_prune: dict[str, int] = {}
        self._load()

    def _load(self) -> None:
        raw = (
            self._state_store.load_json(self._store_key, {})
            if self._state_store is not None
            else read_json_safe(self.path, {})
        )
        if not isinstance(raw, dict) or not raw:
            return
        raw_nodes = raw.get("nodes")
        if isinstance(raw_nodes, list):
            for item in raw_nodes:
                if isinstance(item, dict):
                    node = GraphNode.from_dict(item)
                    if node.id:
                        self.nodes[node.id] = node
        raw_edges = raw.get("edges")
        if isinstance(raw_edges, list):
            for item in raw_edges:
                if isinstance(item, dict):
                    edge = GraphEdge.from_dict(item)
                    if edge.src in self.nodes and edge.dst in self.nodes and edge.src != edge.dst:
                        self._adj.setdefault(edge.src, {})[edge.dst] = edge

    def save(self) -> None:
        edges_list = [e.to_dict() for dsts in self._adj.values() for e in dsts.values()]
        data: dict[str, object] = {
            "agent_id": self.agent_id,
            "nodes": [n.to_dict() for n in self.nodes.values()],
            "edges": edges_list,
            "last_top_nodes": self.last_top_nodes[:8],
            "last_top_tools": self.last_top_tools[:8],
            "last_prune": self.last_prune,
        }
        if self._state_store is not None:
            self._state_store.save_json(self._store_key, data)
        else:
            atomic_write_json(self.path, data)

    def reset(self) -> None:
        self.nodes.clear()
        self._adj.clear()
        self.last_top_nodes.clear()
        self.last_top_tools.clear()
        self.last_prune.clear()
        self.save()

    @property
    def edge_count(self) -> int:
        return sum(len(dsts) for dsts in self._adj.values())

    def upsert_node(
        self,
        node_id: str,
        kind: str,
        label: str,
        *,
        summary: str = "",
        pinned: bool = False,
        now_ts: float | None = None,
    ) -> GraphNode:
        ts = now_ts if now_ts is not None else time.time()
        existing = self.nodes.get(node_id)
        if existing is not None:
            existing.label = label.strip()[:120] or existing.label
            if summary:
                existing.summary = summary.strip()[:240]
            existing.pinned = existing.pinned or pinned
            existing.last_seen_ts = ts
            return existing
        node = GraphNode(
            id=node_id,
            kind=kind,
            label=label,
            summary=summary,
            pinned=pinned,
            last_seen_ts=ts,
        )
        self.nodes[node_id] = node
        return node

    def link(
        self,
        src: str,
        dst: str,
        *,
        relation: str = "relates_to",
        weight: float = 0.5,
        bidirectional: bool = True,
        now_ts: float | None = None,
    ) -> None:
        if src == dst or src not in self.nodes or dst not in self.nodes:
            return
        ts = now_ts if now_ts is not None else time.time()
        self._set_directed_edge(src, dst, relation, weight, ts)
        if bidirectional:
            self._set_directed_edge(dst, src, relation, weight, ts)

    def _set_directed_edge(
        self, src: str, dst: str, relation: str, weight: float, ts: float
    ) -> None:
        dsts = self._adj.setdefault(src, {})
        existing = dsts.get(dst)
        if existing is not None:
            existing.weight = _clamp_weight(max(existing.weight, weight))
            existing.relation = relation
            existing.last_activated_ts = ts
        else:
            dsts[dst] = GraphEdge(
                src=src,
                dst=dst,
                relation=relation,
                weight=weight,
                last_activated_ts=ts,
            )

    def reinforce_hebbian(
        self,
        src: str,
        dst: str,
        *,
        ok: bool = True,
        relation: str = "co_activated",
        lr: float = DEFAULT_HEBBIAN_LR,
        now_ts: float | None = None,
    ) -> None:
        """Hebbian update: strengthen co-activated links on success, gently decay on failure."""
        if src == dst or src not in self.nodes or dst not in self.nodes:
            return
        ts = now_ts if now_ts is not None else time.time()
        for a, b in ((src, dst), (dst, src)):
            dsts = self._adj.setdefault(a, {})
            edge = dsts.get(b)
            if edge is None:
                init_w = 0.45 if ok else 0.15
                dsts[b] = GraphEdge(
                    src=a, dst=b, relation=relation, weight=init_w, last_activated_ts=ts
                )
            else:
                if ok:
                    edge.weight = _clamp_weight(edge.weight + lr * (1.0 - edge.weight))
                else:
                    edge.weight = _clamp_weight(edge.weight * 0.85)
                edge.last_activated_ts = ts

    def register_tool_catalog(
        self, tools: list[tuple[str, str]], *, now_ts: float | None = None
    ) -> None:
        """Ensure every available tool is represented as a pinned 'tool' node linked to its concepts."""
        ts = now_ts if now_ts is not None else time.time()
        for name, desc in tools:
            tid = f"tool:{name}"
            self.upsert_node(tid, "tool", name, summary=desc, pinned=True, now_ts=ts)
            tokens = _extract_keywords(f"{name.replace('_', ' ')} {desc}")
            for tok in tokens[:8]:
                cid = f"concept:{tok}"
                self.upsert_node(cid, "concept", tok, now_ts=ts)
                self.link(tid, cid, relation="handles", weight=0.65, bidirectional=True, now_ts=ts)

    def extract_anchors(
        self,
        *,
        text: str = "",
        active_files: list[str] | None = None,
        will_mode: str = "",
        active_task_id: str = "",
        last_action: str = "",
    ) -> dict[str, float]:
        """Build initial anchor activation vector s from current dialogue, files, Will, and task."""
        anchors: dict[str, float] = {}
        if active_task_id:
            tid = f"task:{active_task_id}"
            if tid in self.nodes:
                anchors[tid] = 1.0
        if will_mode:
            cid = f"concept:{will_mode.lower()}"
            if cid in self.nodes:
                anchors[cid] = max(anchors.get(cid, 0.0), 0.75)
        if last_action:
            tool_id = f"tool:{last_action}"
            if tool_id in self.nodes:
                anchors[tool_id] = max(anchors.get(tool_id, 0.0), 0.5)
        for fpath in active_files or []:
            fid = f"file:{fpath.strip().lstrip('/')}"
            if fid in self.nodes:
                anchors[fid] = max(anchors.get(fid, 0.0), 0.85)
        for tok in _extract_keywords(text):
            for prefix in ("concept:", "file:", "tool:", "fact:", "task:"):
                nid = f"{prefix}{tok}"
                if nid in self.nodes:
                    anchors[nid] = max(anchors.get(nid, 0.0), 0.9)
        return anchors

    def activate(
        self,
        anchors: dict[str, float],
        *,
        gamma: float = DEFAULT_GAMMA,
        steps: int = DEFAULT_PPR_STEPS,
    ) -> dict[str, float]:
        """Personalized PageRank (Spreading Activation) with D^-1 W Fan Effect normalization."""
        valid = {nid: float(w) for nid, w in anchors.items() if nid in self.nodes and w > 0.0}
        if not valid:
            return {}
        s_sum = sum(valid.values())
        s_vec = {nid: w / s_sum for nid, w in valid.items()}

        # Precompute outgoing weight sums (degree D) for Fan Effect normalization.
        out_sums: dict[str, float] = {}
        for src, dsts in self._adj.items():
            total = sum(e.weight for e in dsts.values())
            if total > 0.0:
                out_sums[src] = total

        a: dict[str, float] = dict(s_vec)
        restart = 1.0 - gamma
        for _ in range(max(1, steps)):
            nxt: dict[str, float] = {nid: restart * val for nid, val in s_vec.items()}
            for src, src_act in a.items():
                if src_act < 1e-9:
                    continue
                deg = out_sums.get(src)
                if not deg:
                    continue
                scale = gamma * src_act / deg
                for dst, edge in self._adj[src].items():
                    nxt[dst] = nxt.get(dst, 0.0) + scale * edge.weight
            a = nxt
        return a

    def select_context(
        self,
        anchors: dict[str, float],
        *,
        max_nodes: int = 8,
        max_tools: int = 6,
        gamma: float = DEFAULT_GAMMA,
        steps: int = DEFAULT_PPR_STEPS,
    ) -> ContextSlice:
        """Run spreading activation and return top non-tool context nodes plus top tools."""
        scores = self.activate(anchors, gamma=gamma, steps=steps)
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)

        top_nodes: list[tuple[GraphNode, float]] = []
        top_tools: list[tuple[str, float]] = []
        for nid, sc in ranked:
            node = self.nodes.get(nid)
            if node is None:
                continue
            if node.kind == "tool":
                if len(top_tools) < max_tools:
                    top_tools.append((node.label, round(sc, 4)))
            elif len(top_nodes) < max_nodes:
                top_nodes.append((node, round(sc, 4)))
            if len(top_nodes) >= max_nodes and len(top_tools) >= max_tools:
                break

        self.last_top_nodes = [
            {"id": n.id, "kind": n.kind, "label": n.label, "score": sc}
            for n, sc in top_nodes
        ]
        self.last_top_tools = [{"name": name, "score": sc} for name, sc in top_tools]
        return ContextSlice(
            anchors=anchors,
            top_nodes=top_nodes,
            top_tools=top_tools,
            scores=scores,
        )

    def prune_synapses(
        self,
        *,
        now_ts: float | None = None,
        half_life_s: float = DEFAULT_HALF_LIFE_S,
        min_weight: float = DEFAULT_PRUNE_THRESHOLD,
        max_deg: int = MAX_EDGES_PER_NODE,
    ) -> PruneStats:
        """STILLNESS synaptic pruning: exponential time decay, weak-edge removal, degree cap."""
        ts = now_ts if now_ts is not None else time.time()
        edges_before = self.edge_count

        for src in list(self._adj.keys()):
            dsts = self._adj[src]
            surviving: dict[str, GraphEdge] = {}
            for dst, edge in dsts.items():
                dt = max(0.0, ts - edge.last_activated_ts)
                decayed = edge.weight * math.pow(0.5, dt / max(1.0, half_life_s))
                if decayed >= min_weight:
                    edge.weight = _clamp_weight(decayed)
                    surviving[dst] = edge
            if len(surviving) > max_deg:
                ordered = sorted(
                    surviving.items(), key=lambda kv: kv[1].weight, reverse=True
                )[:max_deg]
                surviving = dict(ordered)
            if surviving:
                self._adj[src] = surviving
            else:
                self._adj.pop(src, None)

        # Remove unpinned isolated nodes (never drop tool or pinned fact nodes).
        referenced: set[str] = set(self._adj.keys())
        for dsts in self._adj.values():
            referenced.update(dsts.keys())
        removed_nodes = 0
        for nid in list(self.nodes.keys()):
            node = self.nodes[nid]
            if not node.pinned and node.kind != "tool" and nid not in referenced:
                self.nodes.pop(nid, None)
                removed_nodes += 1

        edges_after = self.edge_count
        stats = PruneStats(
            edges_before=edges_before,
            edges_after=edges_after,
            edges_pruned=max(0, edges_before - edges_after),
            nodes_removed=removed_nodes,
        )
        self.last_prune = {
            "edges_before": stats.edges_before,
            "edges_after": stats.edges_after,
            "edges_pruned": stats.edges_pruned,
            "nodes_removed": stats.nodes_removed,
        }
        self.save()
        return stats

    def prompt_summary(self, slc: ContextSlice) -> str:
        """Compact English rendering of the activated subgraph for the current HumanMessage."""
        if not slc.top_nodes and not slc.top_tools:
            return ""
        parts: list[str] = []
        if slc.top_nodes:
            items = [
                f"[{sc:.2f}] {n.kind}:{n.label}" + (f" ({n.summary[:70]})" if n.summary else "")
                for n, sc in slc.top_nodes[:6]
            ]
            parts.append("Activated context subgraph: " + "; ".join(items))
        if slc.top_tools:
            t_items = [f"{name}({sc:.2f})" for name, sc in slc.top_tools[:6]]
            parts.append("Graph-activated tools: " + ", ".join(t_items))
        return "\n".join(parts)

    def snapshot(self) -> dict[str, object]:
        return {
            "nodes_count": len(self.nodes),
            "edges_count": self.edge_count,
            "top_nodes": list(self.last_top_nodes),
            "top_tools": list(self.last_top_tools),
            "last_prune": dict(self.last_prune),
        }


def _extract_keywords(text: str) -> list[str]:
    """Extract normalized unique keywords/filenames from arbitrary text."""
    seen: set[str] = set()
    out: list[str] = []
    for m in _TOKEN_RE.findall(text.lower()):
        tok = m.strip("._-/")
        if len(tok) < 3 or tok in _STOPWORDS or tok in seen:
            continue
        seen.add(tok)
        out.append(tok)
    return out
