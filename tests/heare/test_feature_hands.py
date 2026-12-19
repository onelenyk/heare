"""Tests for the native-hands plugin feature: skills routed to the part."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any

from heare.plugins import CallContext, Failed, Failure, Kernel, Ok
from heare.plugins.adapters import AllowAll, DenyAll, MemoryBackend


class _Parts:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.answer: dict[str, Any] = {"ok": True, "result": "done"}

    async def call_channel(self, channel: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((channel, name, args))
        return self.answer


class _Clock:
    def now(self) -> float:
        return 1_760_000_000.0

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)


def _hands_dir(tmp_path: Path) -> Path:
    import heare.features as features_pkg

    target = tmp_path / "features"
    target.mkdir()
    shutil.copytree(
        Path(features_pkg.__file__).parent / "hands",
        target / "hands",
    )
    return target


async def _boot(tmp_path: Path, parts: _Parts, approver: Any = None) -> Kernel:
    kernel = Kernel(clock=_Clock(), backend=MemoryBackend(),
                    approver=approver or AllowAll(),
                    services={"parts": parts})
    await kernel.boot(features_dir=_hands_dir(tmp_path))
    return kernel


async def test_hands_skills_are_declared_under_the_part_names(tmp_path):
    parts = _Parts()
    kernel = await _boot(tmp_path, parts)
    try:
        names = set(kernel.capability_names())
        assert {
            "mcp__native_hands.run",
            "mcp__native_hands.read_file",
            "mcp__native_hands.write_file",
            "mcp__native_hands.review",
        } <= names
    finally:
        await kernel.stop()


async def test_a_local_read_skill_calls_the_part_by_channel(tmp_path):
    parts = _Parts()
    parts.answer = {"ok": True, "result": "file text"}
    kernel = await _boot(tmp_path, parts, approver=DenyAll())
    try:
        result = await kernel.call(
            "mcp__native_hands.read_file", {"path": "a.txt"},
            ctx=CallContext(trace="t-read"),
        )
        assert result == Ok("file text")
        assert parts.calls == [("native-hands", "read_file", {"path": "a.txt"})]
    finally:
        await kernel.stop()


async def test_an_exec_skill_is_gated_before_the_part_is_called(tmp_path):
    parts = _Parts()
    kernel = await _boot(tmp_path, parts, approver=DenyAll())
    try:
        result = await kernel.call(
            "mcp__native_hands.run", {"command": "echo hi"},
            ctx=CallContext(trace="t-run"),
        )
        assert isinstance(result, Failed)
        assert result.kind == Failure.DENIED
        assert parts.calls == []
    finally:
        await kernel.stop()


async def test_a_failed_part_answer_is_reported_as_failed_text(tmp_path):
    parts = _Parts()
    parts.answer = {"ok": False, "result": "the command failed"}
    kernel = await _boot(tmp_path, parts)
    try:
        result = await kernel.call(
            "mcp__native_hands.run", {"command": "false"},
            ctx=CallContext(trace="t-fail"),
        )
        assert result == Ok("Failed: the command failed")
    finally:
        await kernel.stop()
