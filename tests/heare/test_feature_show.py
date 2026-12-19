"""Tests for the show plugin feature: cards in chat."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any

from heare.plugins import Kernel, Ok
from heare.plugins.adapters import AllowAll, MemoryBackend

SHOW = (Path(__file__).resolve().parents[2] / "packages" / "heare"
        / "heare" / "features" / "show")


class FakeClock:
    def now(self) -> float:
        return 1000.0

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)


class FakeShow:
    def __init__(self, answer: str = "Shown.") -> None:
        self.calls: list[dict[str, Any]] = []
        self.answer = answer

    async def show(self, arguments: dict[str, Any]) -> str:
        self.calls.append(arguments)
        return self.answer


def features_dir(tmp_path: Path) -> Path:
    root = tmp_path / "features"
    root.mkdir()
    shutil.copytree(SHOW, root / "show",
                    ignore=shutil.ignore_patterns("__pycache__"))
    return root


async def boot(tmp_path: Path, show: FakeShow) -> Kernel:
    kernel = Kernel(clock=FakeClock(), backend=MemoryBackend(),
                    approver=AllowAll(), services={"show": show})
    await kernel.boot(features_dir=features_dir(tmp_path))
    return kernel


async def test_boot_exposes_the_show_tool_schema_and_capability(tmp_path):
    catalog: list[dict[str, Any]] = []
    kernel = Kernel(clock=FakeClock(), backend=MemoryBackend(),
                    approver=AllowAll(), services={"show": FakeShow()})
    kernel.on("model.tool", lambda ctx, data: catalog.append(data))
    await kernel.boot(features_dir=features_dir(tmp_path))
    try:
        await asyncio.sleep(0)
        assert [entry["name"] for entry in catalog] == ["show.show"]
        entry = catalog[0]
        assert entry["model"] == "show"
        assert entry["effect"] == "local"
        assert entry["tier"] == "read"
        assert entry["toolsets"] == ["voice", "work"]
        assert entry["acknowledging"] is True
        assert entry["parameters"]["type"] == "object"
        assert entry["parameters"]["required"] == ["say"]
        assert "say" in entry["parameters"]["properties"]
        assert kernel.capability_names() == ["show.show"]
        assert kernel.capability_owners()["show.show"] == "show"
    finally:
        await kernel.stop()


async def test_tool_call_passes_arguments_to_the_show_service(tmp_path):
    show = FakeShow()
    kernel = await boot(tmp_path, show)
    try:
        args = {"say": "Here is the table.", "html": "<h3>Numbers</h3>"}
        result = await kernel.call("show.show", args)
        assert result == Ok("Shown.")
        assert show.calls == [args]
    finally:
        await kernel.stop()


async def test_tool_call_returns_the_service_value(tmp_path):
    show = FakeShow("Card displayed.")
    kernel = await boot(tmp_path, show)
    try:
        result = await kernel.call("show.show", {"say": "Look."})
        assert result == Ok("Card displayed.")
    finally:
        await kernel.stop()
