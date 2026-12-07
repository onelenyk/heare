"""Tests for unified 1-process ``heare-hands`` entrypoint."""

from __future__ import annotations

import asyncio

import pytest

from heare import hands
from heare.cli_hands import RESTART
from heare.config import Settings


@pytest.mark.asyncio
async def test_run_all_runs_native_and_cli_concurrently_with_restart(monkeypatch):
    started: list[str] = []
    cli_calls = 0

    async def fake_native(settings: Settings | None = None) -> int:
        started.append("native")
        await asyncio.sleep(0.02)
        return 0

    async def fake_cli(settings: Settings | None = None) -> int:
        nonlocal cli_calls
        cli_calls += 1
        started.append(f"cli-{cli_calls}")
        if cli_calls == 1:
            return RESTART
        return 0

    monkeypatch.setattr(hands, "run_native", fake_native)
    monkeypatch.setattr(hands, "run_cli", fake_cli)

    code = await hands.run_all(Settings(url=""))
    assert code == 0
    assert started == ["native", "cli-1", "cli-2"]
