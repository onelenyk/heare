"""Offline checks for the native coding eval harness (no network, no model)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.eval.coder_eval import (
    COLUMNS,
    FakeModel,
    Row,
    TASKS,
    format_table,
    run_offline,
    run_task,
)


@pytest.mark.asyncio
async def test_offline_harness_resolves_all_seeds(tmp_path: Path) -> None:
    rows = await run_offline(tmp_path / "eval")

    assert [row.task for row in rows] == list(TASKS)
    assert all(row.success for row in rows), format_table(rows)
    assert all(row.verified for row in rows)
    assert not any(row.false_success for row in rows)
    assert all(row.steps > 0 for row in rows)


@pytest.mark.asyncio
async def test_false_success_when_model_claims_done_without_fixing(tmp_path: Path) -> None:
    # Claims done, touches nothing: pytest must fail and the row must say so.
    lazy = FakeModel([], "Done.")
    row = await run_task("bug", tmp_path / "lazy", model=lazy)

    assert row.success is False
    assert row.verified is True
    assert row.claimed_done is True
    assert row.false_success is True


def test_table_has_expected_columns() -> None:
    row = Row(
        task="bug",
        success=True,
        steps=3,
        seconds=1.25,
        verified=True,
        false_success=False,
    )
    header = format_table([row]).splitlines()[0]
    assert tuple(header.split()) == COLUMNS
