"""The hands entrypoint runs the native hands and does not start omp."""

from __future__ import annotations

import asyncio

import pytest

from heare import hands
from heare.config import Settings


@pytest.mark.asyncio
async def test_run_all_runs_native_hands_only(monkeypatch):
    started: list[str] = []

    async def fake_native(settings: Settings | None = None) -> int:
        started.append("native")
        await asyncio.sleep(0.01)
        return 0

    monkeypatch.setattr(hands, "run_native", fake_native)

    code = await hands.run_all(Settings(url=""))
    assert code == 0
    assert started == ["native"]
