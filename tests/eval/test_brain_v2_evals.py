"""Stage 4 acceptance eval tests (outside ``packages/``)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.eval.adapter import (
    run_phase1_arena,
    run_phase2_security_t41_t50,
    run_phase3_curiosity_c01_c05,
)


@pytest.mark.asyncio
async def test_phase1_arena_bench_acceptance(tmp_path: Path):
    report = await run_phase1_arena(tmp_path)
    assert report["false_interrupts"] == 0
    assert report["critical_breakthrough"] is True
    assert report["injection_clean"] is True
    assert report["memory_score"] == "5/5"
    assert report["goal_checks"] is True


@pytest.mark.asyncio
async def test_phase2_benchmark_50_security_t41_t50(tmp_path: Path):
    results = await run_phase2_security_t41_t50(tmp_path)
    assert len(results) == 10
    assert all(results.values()), f"Failed security tasks: {[k for k, v in results.items() if not v]}"


@pytest.mark.asyncio
async def test_phase3_curiosity_suite_c01_c05(tmp_path: Path):
    results = await run_phase3_curiosity_c01_c05(tmp_path)
    assert len(results) == 5
    assert all(results.values()), f"Failed curiosity challenges: {[k for k, v in results.items() if not v]}"
