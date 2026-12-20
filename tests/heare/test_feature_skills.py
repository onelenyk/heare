"""Tests for the skills plugin feature: boot, forwarding, and exposed capability."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from heare.kernel import CallContext, Failed, Failure, Kernel, Ok
from heare.kernel.adapters import AllowAll, MemoryBackend

PLUGINS = Path(__file__).resolve().parents[2] / "packages" / "heare" / "heare" / "plugins"


class FakeSkills:
    def __init__(self, answer: str = '{"ok": true, "skills": []}') -> None:
        self.calls: list[dict[str, Any]] = []
        self.answer = answer

    async def run(self, arguments: dict[str, Any]) -> str:
        self.calls.append(arguments)
        return self.answer


def plugins_dir(tmp_path: Path) -> Path:
    root = tmp_path / "plugins"
    root.mkdir()
    (root / "skills").symlink_to(
        PLUGINS / "skills", target_is_directory=True,
    )
    return root


async def boot(tmp_path: Path, skills: FakeSkills) -> Kernel:
    kernel = Kernel(
        backend=MemoryBackend(),
        approver=AllowAll(),
        services={"skills": skills},
    )
    await kernel.boot(plugins_dir=plugins_dir(tmp_path))
    return kernel


async def test_boot_exposes_the_skills_capability_and_tool(tmp_path: Path):
    skills = FakeSkills()
    kernel = await boot(tmp_path, skills)
    try:
        assert kernel.capability_names() == ["skills.skills"]
        assert kernel.capability_owners()["skills.skills"] == "skills"
        state = kernel.plugins["skills"]
        assert state.about == "Local procedural Markdown skills."
        assert state.needs == ("skills",)
    finally:
        await kernel.stop()


async def test_call_forwards_arguments_to_the_service(tmp_path: Path):
    skills = FakeSkills('{"ok": true, "status": "created"}')
    kernel = await boot(tmp_path, skills)
    try:
        args = {"action": "create", "name": "demo", "content": "steps"}
        result = await kernel.call("skills.skills", args, ctx=CallContext(trace="t1"))
        assert result == Ok('{"ok": true, "status": "created"}')
        assert skills.calls == [args]
    finally:
        await kernel.stop()


async def test_service_failure_is_reported_as_failed(tmp_path: Path):
    class BrokenSkills(FakeSkills):
        async def run(self, arguments: dict[str, Any]) -> str:
            raise RuntimeError("root unavailable")

    kernel = await boot(tmp_path, BrokenSkills())
    try:
        result = await kernel.call("skills.skills", {"action": "list"},
                                   ctx=CallContext(trace="t2"))
        assert isinstance(result, Failed)
        assert result.kind == Failure.ERROR
        assert "root unavailable" in result.message
    finally:
        await kernel.stop()
