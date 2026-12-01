"""Tests for non-blocking WorkerDispatcher and MergeGate integration."""

from __future__ import annotations

import asyncio

import pytest

from sasori.runtime.monitor import MergeGate
from sasori.runtime.workers import WorkerDispatcher


@pytest.mark.asyncio
async def test_worker_dispatcher_spawn_is_non_blocking() -> None:
    dispatcher = WorkerDispatcher()
    gate = asyncio.Event()

    async def _slow_work() -> tuple[bool, str]:
        await gate.wait()
        return True, "tests 119/119 passed"

    job = dispatcher.spawn("run tests", _slow_work, based_on_epoch=1)
    assert job.status == "running"
    assert len(dispatcher.active_jobs()) == 1
    assert dispatcher.drain_completed() == []

    gate.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert job.status == "done"
    assert job.ok is True
    assert dispatcher.active_jobs() == []

    merge_gate = MergeGate(epoch=1)
    verdicts = dispatcher.to_verdicts(current_epoch=merge_gate.epoch)
    assert len(verdicts) == 1
    decision = merge_gate.admit(verdicts[0], phase="dialogue")
    assert decision.admitted
    inner = merge_gate.format_inner([decision])
    assert inner is not None
    assert "tests 119/119 passed" in inner


@pytest.mark.asyncio
async def test_worker_dispatcher_exception_becomes_risk_verdict() -> None:
    dispatcher = WorkerDispatcher()

    async def _boom() -> tuple[bool, str]:
        raise RuntimeError("sandbox crashed")

    job = dispatcher.spawn("run build", _boom, based_on_epoch=2)
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert job.status == "failed"
    assert job.ok is False

    merge_gate = MergeGate(epoch=2)
    verdicts = dispatcher.to_verdicts(current_epoch=merge_gate.epoch)
    assert len(verdicts) == 1
    assert verdicts[0].kind == "risk"
    decision = merge_gate.admit(verdicts[0], phase="busy")
    assert decision.admitted


@pytest.mark.asyncio
async def test_worker_dispatcher_cancel_does_not_emit_result() -> None:
    dispatcher = WorkerDispatcher()
    never = asyncio.Event()

    async def _hang() -> tuple[bool, str]:
        await never.wait()
        return True, "unreachable"

    job = dispatcher.spawn("long scan", _hang)
    await asyncio.sleep(0)
    assert await dispatcher.cancel(job.job_id) is True
    assert job.status == "cancelled"
    assert dispatcher.drain_completed() == []
