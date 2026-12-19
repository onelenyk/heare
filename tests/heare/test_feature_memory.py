"""Memory as a plugin feature: the durable memory tool forwards to memory_tool."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from heare.plugins import CallContext, Failed, Kernel, Ok
from heare.plugins.adapters import AllowAll, MemoryBackend


class _MemoryTool:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.answer = '{"ok": true}'
        self.error: Exception | None = None

    async def run(self, arguments: dict[str, Any]) -> str:
        self.calls.append(arguments)
        if self.error is not None:
            raise self.error
        return self.answer


def _features_dir(tmp_path: Path) -> Path:
    import heare.features as features_pkg

    target = tmp_path / "features"
    target.mkdir()
    shutil.copytree(
        Path(features_pkg.__file__).parent / "memory",
        target / "memory",
    )
    return target


async def _boot(tmp_path: Path, service: _MemoryTool) -> Kernel:
    kernel = Kernel(
        backend=MemoryBackend(),
        approver=AllowAll(),
        services={"memory_tool": service},
    )
    await kernel.boot(features_dir=_features_dir(tmp_path))
    return kernel


async def test_boot_exposes_the_memory_capability(tmp_path):
    service = _MemoryTool()
    kernel = await _boot(tmp_path, service)
    try:
        assert "memory.memory" in kernel.capability_names()
    finally:
        await kernel.stop()


async def test_memory_tool_forwards_arguments_to_the_service(tmp_path):
    service = _MemoryTool()
    service.answer = '{"ok": true, "target": "user"}'
    kernel = await _boot(tmp_path, service)
    try:
        args = {"target": "user", "action": "add", "content": "likes tea"}
        result = await kernel.call(
            "memory.memory", args, ctx=CallContext(trace="t-memory"),
        )
        assert result == Ok('{"ok": true, "target": "user"}')
        assert service.calls == [args]
    finally:
        await kernel.stop()


async def test_memory_tool_service_error_becomes_a_failed_call(tmp_path):
    service = _MemoryTool()
    service.error = RuntimeError("store unavailable")
    kernel = await _boot(tmp_path, service)
    try:
        result = await kernel.call(
            "memory.memory",
            {"target": "facts", "action": "remove", "old_text": "x"},
            ctx=CallContext(trace="t-memory-error"),
        )
        assert isinstance(result, Failed)
        assert len(service.calls) == 1
    finally:
        await kernel.stop()
