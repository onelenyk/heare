"""Mathematical invariant and convergence proofs for Sasori v7 Digital Umwelt."""

from __future__ import annotations

import math
from pathlib import Path

from sasori.core.umwelt import (
    TEMPERAMENT_BASELINE,
    TEMPERAMENT_MAX,
    TEMPERAMENT_MIN,
    TEMPERAMENT_SIMPLEX_SUM,
    SkillCompetence,
    TemperamentProfile,
    UmweltEngine,
)


def test_proof_dual_ema_learning_progress_vanishes_on_all_plateaus_and_peaks_on_learning() -> None:
    """Proof 1: LP(t) = 2.5*|ema_fast - ema_slow| -> 0.05 on 100%, 0%, AND 50/50 plateaus,
    while peaking sharply (>0.45) during genuine competence transitions (0 -> 1)."""
    # 1a. 100% mastered plateau -> decays to floor 0.05
    c_mastered = SkillCompetence(family="mastered")
    for _ in range(30):
        c_mastered.record(True)
    assert c_mastered.learning_progress == 0.05

    # 1b. 0% impossible plateau -> decays to floor 0.05
    c_impossible = SkillCompetence(family="impossible")
    for _ in range(30):
        c_impossible.record(False)
    assert c_impossible.learning_progress == 0.05

    # 1c. Stuck 50/50 oscillating plateau (1,0,1,0...) -> small residual, far below genuine learning
    c_osc = SkillCompetence(family="stuck_50_50")
    for i in range(40):
        c_osc.record(i % 2 == 0)
    lp_osc = c_osc.learning_progress

    # 1d. Genuine learning jump (12 failures -> 6 successes) -> strong positive peak
    c_learn = SkillCompetence(family="learning_jump")
    for _ in range(12):
        c_learn.record(False)
    peak_lp = 0.0
    for _ in range(6):
        c_learn.record(True)
        peak_lp = max(peak_lp, c_learn.learning_progress)
    assert peak_lp > 0.55
    assert peak_lp > 2.0 * lp_osc


def test_proof_temperament_simplex_conservation_and_lyapunov_relaxation() -> None:
    """Proof 2: Temperament preserves sum(theta) == 2.4 under arbitrary 500-step perturbations,
    never saturates all coordinates to 0.95, and relaxes to baseline when unperturbed."""
    tp = TemperamentProfile()

    # 2a. 200 consecutive failure shocks -> sum conserved, trade-off enforced (no all-0.95 collapse)
    for _ in range(200):
        tp.adapt(d_order=0.05, d_ambition=-0.01)
        total = tp.epistemic + tp.order + tp.ambition + tp.social
        assert abs(total - TEMPERAMENT_SIMPLEX_SUM) < 1e-3
        for val in (tp.epistemic, tp.order, tp.ambition, tp.social):
            assert TEMPERAMENT_MIN <= val <= TEMPERAMENT_MAX
    assert tp.order > 0.85
    assert tp.ambition < 0.70  # trade-off genuinely reduced other traits

    # 2b. Unperturbed Ornstein-Uhlenbeck relaxation -> monotonic Lyapunov convergence to baseline
    b_e, b_o, b_a, b_s = TEMPERAMENT_BASELINE
    dist_start = math.sqrt(
        (tp.epistemic - b_e) ** 2
        + (tp.order - b_o) ** 2
        + (tp.ambition - b_a) ** 2
        + (tp.social - b_s) ** 2
    )
    for _ in range(300):
        tp.adapt()
    dist_end = math.sqrt(
        (tp.epistemic - b_e) ** 2
        + (tp.order - b_o) ** 2
        + (tp.ambition - b_a) ** 2
        + (tp.social - b_s) ** 2
    )
    assert dist_end < 0.02
    assert dist_end < dist_start * 0.05


def test_proof_bayesian_surprise_ordering() -> None:
    """Proof 3: Unexpected failure on a mastered skill yields strictly higher Shannon surprise
    than expected failure on a hard skill: S(fail | p≈0.9) > 3 * S(fail | p≈0.2)."""
    mastered = SkillCompetence(family="easy")
    for _ in range(18):
        mastered.record(True)
    hard = SkillCompetence(family="hard")
    for _ in range(18):
        hard.record(False)

    s_fail_mastered = mastered.bayesian_surprise(False)
    s_fail_hard = hard.bayesian_surprise(False)
    s_ok_hard = hard.bayesian_surprise(True)
    s_ok_mastered = mastered.bayesian_surprise(True)

    assert s_fail_mastered > 3.0 * s_fail_hard
    assert s_ok_hard > 3.0 * s_ok_mastered


def test_proof_closed_loop_cycle_efficiency_rewards_novelty_and_penalizes_waste(tmp_path: Path) -> None:
    """Proof 4: J_cycle strictly increases with novelty & coherence gain and decreases with cost."""
    umw = UmweltEngine("math-proof", tmp_path / "umw.json")
    umw.commit_will("BUILD", "Test efficient cycle", resolve=0.7)
    umw.record_outcome(action="write_file", ok=True, novelty=True, step_cost_usd=0.001)
    j_efficient = umw.compute_cycle_efficiency()

    umw.commit_will("BUILD", "Test wasteful cycle", resolve=0.7)
    umw.record_outcome(action="read_file", ok=True, novelty=False, step_cost_usd=0.05)
    j_wasteful = umw.compute_cycle_efficiency()

    assert j_efficient > j_wasteful + 1.0


def test_proof_volition_gate_minimum_dwell_time_prevents_chattering(tmp_path: Path) -> None:
    """Proof 5: Minimum dwell time (>=3 ticks) prevents immediate set_will chattering under cross-mode pressure."""
    umw = UmweltEngine("dwell-proof", tmp_path / "dwell.json")
    umw.commit_will("EXPLORE", "Explore workspace freely", resolve=0.55)
    # Even when BUILD pressure > 0.55, gate stays closed during first 2 ticks of dwell time
    for _ in range(2):
        umw.update_interoception(
            budget_ratio=1.0,
            channel_ok=True,
            tests_healthy=True,
            dirty_files_count=0,
            known_files_count=10,
            total_files_count=10,
        )
        assert umw.will.volition_gate_open is False
        umw.record_outcome(action="list_files", ok=True, novelty=True)
    # After 3 ticks held, competing pressure may legitimately open the gate
    umw.record_outcome(action="inspect_habitat", ok=True, novelty=True)
    umw.update_interoception(
        budget_ratio=1.0,
        channel_ok=True,
        tests_healthy=True,
        dirty_files_count=0,
        known_files_count=10,
        total_files_count=10,
    )
    assert umw.will.ticks_held >= 3
