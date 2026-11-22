"""End-to-end tests for Sandbox CLI, world simulation, and all 5 hardened Evals."""

from __future__ import annotations

from pathlib import Path

import pytest

from sasori.sandbox.evals import (
    eval_memory_and_dreams,
    eval_reflection_usefulness,
    eval_tact_and_silence,
)
from sasori.sandbox.world import run_sandbox


@pytest.mark.asyncio
async def test_cognitive_evals_1_2_3() -> None:
    e1 = await eval_tact_and_silence()
    assert e1.passed, e1.metrics

    e2 = await eval_memory_and_dreams()
    assert e2.passed, e2.metrics

    e3 = await eval_reflection_usefulness()
    assert e3.passed, e3.metrics


@pytest.mark.asyncio
async def test_headless_sandbox_world_dev_day(tmp_path: Path) -> None:
    passed, scorecard = await run_sandbox(
        world="dev-day",
        budget_usd=0.50,
        ticks=50,
        days=7,
        runs_root=tmp_path,
    )
    assert passed, scorecard
    assert scorecard["all_passed"] is True
    assert int(scorecard["virtual_days_simulated"]) >= 7  # type: ignore[arg-type]
    assert float(scorecard["virtual_hours_elapsed"]) >= 100.0  # type: ignore[arg-type]
    assert float(scorecard["budget_spent_usd"]) <= 0.50  # type: ignore[arg-type]
    assert len(scorecard["evals"]) == 5  # type: ignore[arg-type]
