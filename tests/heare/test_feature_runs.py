"""Tests for the runs plugin feature panel."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any

from heare.plugins import CallContext, Failed, Kernel, Ok
from heare.plugins.adapters import AllowAll, MemoryBackend
from heare.reactive.agent.run_store import Run

RUNS = (Path(__file__).resolve().parents[2] / "packages" / "heare"
        / "heare" / "features" / "runs")


class FakeRuns:
    def __init__(self, runs: list[Run] | None = None) -> None:
        self.runs = list(runs or [])
        self.limits: list[int] = []

    def recent(self, limit: int = 40) -> list[Run]:
        self.limits.append(limit)
        return list(self.runs)


async def boot(tmp_path: Path, runs: FakeRuns, *,
               panels: list[dict[str, Any]] | None = None) -> Kernel:
    root = tmp_path / "features"
    root.mkdir()
    shutil.copytree(RUNS, root / "runs",
                    ignore=shutil.ignore_patterns("__pycache__"))
    kernel = Kernel(backend=MemoryBackend(), approver=AllowAll(),
                    services={"runs": runs})
    if panels is not None:
        kernel.on("page.panel", lambda ctx, data: panels.append(data))
    await kernel.boot(features_dir=root)
    return kernel


async def test_boot_publishes_the_runs_panel(tmp_path):
    panels: list[dict[str, Any]] = []
    kernel = await boot(tmp_path, FakeRuns(), panels=panels)
    try:
        await asyncio.sleep(0)
        assert panels == [{
            "id": "runs", "title": "Runs", "group": "work", "order": 10,
            "ui": "runs/runs.js", "css": "runs/runs.css",
            "read": "runs.panel.read", "act": "runs.panel.act",
        }]
        assert kernel.capability_names() == [
            "runs.panel.act", "runs.panel.read",
        ]
    finally:
        await kernel.stop()


async def test_read_builds_the_run_tree_and_labels(tmp_path):
    runs = FakeRuns([
        Run(
            run_id="w1", role="work", parent_run_id="root",
            state="done", workspace="worktree:/tmp/x",
            model_identity={"provider": "deepseek", "model": "deepseek-v4-pro"},
            result={"summary": "fixed add", "files": [{"file": "calc.py"}]},
            updated_at=21.0,
        ),
        Run(
            run_id="root", role="work", state="running",
            workspace="work",
            model_identity={"model": "deepseek-v4-pro"},
            updated_at=10.0,
        ),
        Run(
            run_id="s1", role="research", parent_run_id="root",
            state="failed", workspace="read-only",
            result={"summary": "no answer"}, updated_at=23.0,
        ),
    ])
    kernel = await boot(tmp_path, runs)
    try:
        result = await kernel.call(
            "runs.panel.read", {}, ctx=CallContext(trace="t-read"))
        assert isinstance(result, Ok)
        view = result.value
        assert runs.limits == [40]
        assert view["state"] == "ready"
        assert view["note"] == "Запусків: 3"
        assert view["empty"] == "Запусків ще не було"
        assert view["labels"] == {"files": "файли"}
        assert len(view["runs"]) == 1
        root = view["runs"][0]
        assert root["id"] == "root"
        assert root["role_label"] == "справа"
        assert root["state"] == "running"
        assert root["state_label"] == "виконується"
        assert root["workspace"] == "work"
        assert root["model"] == "deepseek-v4-pro"
        assert root["at"] == 10.0
        children = {child["id"]: child for child in root["children"]}
        assert set(children) == {"w1", "s1"}
        assert children["w1"]["state_label"] == "готово"
        assert children["w1"]["workspace"] == "робоче дерево"
        assert children["w1"]["summary"] == "fixed add"
        assert children["w1"]["files"] == 1
        assert children["s1"]["role_label"] == "дослідник"
        assert children["s1"]["state_label"] == "не вдалося"
        assert children["s1"]["workspace"] == "лише читання"
    finally:
        await kernel.stop()


async def test_read_of_an_empty_store_says_so(tmp_path):
    kernel = await boot(tmp_path, FakeRuns())
    try:
        result = await kernel.call(
            "runs.panel.read", {}, ctx=CallContext(trace="t-empty"))
        assert isinstance(result, Ok)
        assert result.value["note"] == "Запусків ще не було"
        assert result.value["empty"] == "Запусків ще не було"
        assert result.value["runs"] == []
    finally:
        await kernel.stop()


async def test_tree_stops_at_depth(tmp_path):
    runs = FakeRuns([
        Run(run_id="a", role="work", state="running"),
        Run(run_id="b", role="work", parent_run_id="a"),
        Run(run_id="c", role="work", parent_run_id="b"),
        Run(run_id="d", role="work", parent_run_id="c"),
        Run(run_id="e", role="work", parent_run_id="d"),
    ])
    kernel = await boot(tmp_path, runs)
    try:
        result = await kernel.call(
            "runs.panel.read", {}, ctx=CallContext(trace="t-depth"))
        assert isinstance(result, Ok)
        node = result.value["runs"][0]
        assert node["id"] == "a"
        assert node["children"][0]["id"] == "b"
        assert node["children"][0]["children"][0]["id"] == "c"
        assert node["children"][0]["children"][0]["children"][0]["id"] == "d"
        assert node["children"][0]["children"][0]["children"][0]["children"] == []
    finally:
        await kernel.stop()


async def test_an_unknown_action_is_refused(tmp_path):
    kernel = await boot(tmp_path, FakeRuns())
    try:
        result = await kernel.call(
            "runs.panel.act", {"name": "delete", "value": True},
            ctx=CallContext(trace="t-act"))
        assert isinstance(result, Failed)
        assert "unknown action: delete" in result.message
    finally:
        await kernel.stop()
