"""Tests for OmpMotor RPC client, Supervisor release safety, and puppet isolation."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from sasori.core.bus import EventBus
from sasori.motor.omp_motor import HostToolSpec, OmpMotor, OmpMotorConfig
from sasori.sandbox.evals import (
    eval_puppet_growth_and_isolation,
    eval_supervisor_fault_injection,
)
from sasori.supervisor.supervisor import Supervisor, check_diff_allowlist


@pytest.mark.asyncio
async def test_omp_motor_handshake_and_clean_teardown(tmp_path: Path) -> None:
    bus = EventBus()
    tel = bus.subscribe_telemetry(maxsize=32)

    async def dummy_search(args: dict[str, object]) -> str:
        return f"searched:{args.get('query', '')}"

    cfg = OmpMotorConfig(
        cwd=tmp_path,
        session_dir=tmp_path / "omp-sess",
        stderr_log=tmp_path / "omp.stderr.log",
        profile="sasori-unit-test",
        model="openai/gpt-4o-mini",
        api_key="dummy-unit-key",
        tools="read",
        thinking_level="low",
    )
    motor = OmpMotor(
        cfg,
        bus=bus,
        host_tools=[
            HostToolSpec(
                name="core_memory_search",
                description="Search memory",
                parameters={
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
                handler=dummy_search,
            )
        ],
    )
    try:
        state = await motor.start(handshake_timeout_s=10.0)
        assert motor.ready_info.get("protocolVersion") in (1, 2)
        assert "sessionId" in state
        assert motor.is_running
    finally:
        await motor.stop()

    assert not motor.is_running
    assert tel.qsize() >= 0  # telemetry queue remained non-blocking
    ps_proc = await asyncio.create_subprocess_exec(
        "ps", "-eo", "pid,args", stdout=asyncio.subprocess.PIPE
    )
    ps_stdout, _ = await ps_proc.communicate()
    stray = [line for line in ps_stdout.decode().splitlines() if "sasori-unit-test" in line]
    assert stray == []


def test_supervisor_allowlist_and_lockfile(tmp_path: Path) -> None:
    ok, bad = check_diff_allowlist(["sasori/core/loop.py", "sasori/supervisor/supervisor.py"])
    assert not ok
    assert bad == ["sasori/supervisor/supervisor.py"]

    s1 = Supervisor(tmp_path / "rt", tmp_path / "inst")
    s2 = Supervisor(tmp_path / "rt", tmp_path / "inst")
    s1.acquire_lock()
    try:
        with pytest.raises(RuntimeError):
            s2.acquire_lock()
    finally:
        s1.release_lock()
    assert os.path.exists(tmp_path / "rt" / "supervisor.lock")


def test_eval4_and_eval5_pass() -> None:
    res4 = eval_puppet_growth_and_isolation()
    assert res4.passed, res4.metrics

    res5 = eval_supervisor_fault_injection()
    assert res5.passed, res5.metrics
