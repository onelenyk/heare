"""Mathematical proofs and performance benchmarks for Sasori v8 ContextActivationGraph."""

from __future__ import annotations

import time
from pathlib import Path

from sasori.core.context_graph import MAX_EDGES_PER_NODE, ContextGraph


def test_proof1_ppr_contraction_convergence(tmp_path: Path) -> None:
    """Proof 1 (Banach Contraction): PPR delta max_v |a^(k+1)(v) - a^(k)(v)| shrinks monotonically."""
    g = ContextGraph("ppr-conv", tmp_path / "cg.json")
    for i in range(12):
        g.upsert_node(f"concept:n{i}", "concept", f"n{i}")
    for i in range(11):
        g.link(f"concept:n{i}", f"concept:n{i + 1}", weight=0.7)
    g.link("concept:n11", "concept:n0", weight=0.5)

    anchors = {"concept:n0": 1.0}
    prev = g.activate(anchors, gamma=0.55, steps=1)
    deltas: list[float] = []
    for k in range(2, 8):
        curr = g.activate(anchors, gamma=0.55, steps=k)
        keys = set(prev) | set(curr)
        delta = max(abs(curr.get(v, 0.0) - prev.get(v, 0.0)) for v in keys)
        deltas.append(delta)
        prev = curr

    # Monotonic decay and tight convergence (< 0.01 by step 7)
    for i in range(len(deltas) - 1):
        assert deltas[i + 1] <= deltas[i] + 1e-9
    assert deltas[-1] < 0.01


def test_proof2_fan_effect_suppresses_noisy_hubs(tmp_path: Path) -> None:
    """Proof 2 (Fan Effect via D^-1 W): A specific 2-hop chain beats a noisy 100-edge hub."""
    g = ContextGraph("fan-proof", tmp_path / "cg.json")
    g.upsert_node("concept:anchor", "concept", "anchor")
    g.upsert_node("concept:hub", "concept", "python")
    g.upsert_node("concept:specific", "concept", "heare_voice")
    g.upsert_node("file:hub_leaf.py", "file", "hub_leaf.py")
    g.upsert_node("file:voice_bug.py", "file", "voice_bug.py")

    g.link("concept:anchor", "concept:hub", weight=0.9)
    g.link("concept:anchor", "concept:specific", weight=0.9)
    # Noisy hub fans out to 100 generic nodes
    g.link("concept:hub", "file:hub_leaf.py", weight=0.9)
    for i in range(99):
        nid = f"file:noise_{i}.py"
        g.upsert_node(nid, "file", f"noise_{i}.py")
        g.link("concept:hub", nid, weight=0.9)
    # Specific node connects cleanly to voice_bug.py
    g.link("concept:specific", "file:voice_bug.py", weight=0.9)

    scores = g.activate({"concept:anchor": 1.0}, gamma=0.55, steps=4)
    assert scores["file:voice_bug.py"] > 10.0 * scores["file:hub_leaf.py"]


def test_proof3_dynamic_tool_activation_selects_relevant_tools(tmp_path: Path) -> None:
    """Proof 3: Anchors for SVG drawing activate write_file/run_script over unrelated tools."""
    g = ContextGraph("tool-proof", tmp_path / "cg.json")
    g.register_tool_catalog([
        ("write_file", "Create or overwrite a python or svg file in workspace"),
        ("run_script", "Execute a python script to render svg or analyze data"),
        ("decline_challenge", "Decline an open challenge"),
        ("record_journal", "Write a reflection note into persistent journal"),
    ])
    g.upsert_node("concept:svg", "concept", "svg")
    g.upsert_node("concept:tree", "concept", "tree")
    g.link("concept:tree", "concept:svg", weight=0.95)

    anchors = g.extract_anchors(text="draw fractal svg tree")
    slc = g.select_context(anchors, max_nodes=5, max_tools=2)
    tool_names = [name for name, _ in slc.top_tools]
    assert "run_script" in tool_names or "write_file" in tool_names
    assert "decline_challenge" not in tool_names


def test_proof4_synaptic_pruning_enforces_decay_and_degree_cap(tmp_path: Path) -> None:
    """Proof 4: STILLNESS pruning decays old edges, caps node degree <= MAX_EDGES_PER_NODE, preserves tools."""
    g = ContextGraph("prune-proof", tmp_path / "cg.json")
    now = 1_000_000.0
    g.upsert_node("tool:run_script", "tool", "run_script", pinned=True, now_ts=now)
    g.upsert_node("concept:center", "concept", "center", now_ts=now)

    # Create 30 fresh edges (exceeding MAX_EDGES_PER_NODE=16) + 5 very old weak edges
    for i in range(30):
        nid = f"file:f{i}.py"
        g.upsert_node(nid, "file", f"f{i}.py", now_ts=now)
        g.link("concept:center", nid, weight=0.3 + 0.02 * i, now_ts=now)
    for i in range(5):
        nid = f"fact:ancient_{i}"
        g.upsert_node(nid, "fact", f"ancient_{i}", now_ts=now - 30 * 86400)
        g.link("concept:center", nid, weight=0.2, now_ts=now - 30 * 86400)

    stats = g.prune_synapses(now_ts=now, half_life_s=3 * 86400, min_weight=0.05, max_deg=MAX_EDGES_PER_NODE)
    assert stats.edges_pruned > 0
    assert len(g._adj.get("concept:center", {})) <= MAX_EDGES_PER_NODE
    assert "tool:run_script" in g.nodes  # pinned tool node never removed


def test_proof5_ppr_performance_1000_nodes_5000_edges(tmp_path: Path) -> None:
    """Proof 5 (Latency): 4-step PPR over 1,000 nodes and 5,000 edges completes in < 50ms."""
    g = ContextGraph("perf-proof", tmp_path / "cg.json")
    for i in range(1000):
        g.upsert_node(f"concept:v{i}", "concept", f"v{i}")
    for i in range(1000):
        for step in (1, 7, 19, 53, 97):
            j = (i + step) % 1000
            g.link(f"concept:v{i}", f"concept:v{j}", weight=0.5, bidirectional=False)

    t0 = time.perf_counter()
    scores = g.activate({"concept:v0": 1.0, "concept:v42": 0.8}, gamma=0.55, steps=4)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert len(scores) > 100
    assert elapsed_ms < 50.0
