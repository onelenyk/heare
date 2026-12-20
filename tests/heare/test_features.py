"""The feature registry: what it lists, what an action changes, and the
work that outlives the request that started it."""

from __future__ import annotations

import asyncio
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from heare.config import Settings
from heare.features import Feature, Features


def _recorder() -> tuple[list[dict], object]:
    events: list[dict] = []

    def emit(kind: str, **data: object) -> None:
        events.append({"kind": kind, **data})

    return events, emit


def _feature(id: str = "demo", *, group: str = "memory", order: int = 10,
             title: str = "Демо", state: str = "ready", note: str = "",
             read=None, write=None) -> Feature:
    async def noop(name: str, value: object) -> None: ...

    return Feature(
        id=id, title=title, about="Тестова фіча.", group=group, order=order,
        read=read or (lambda: {"state": state, "note": note, "controls": []}),
        write=write or noop,
    )


def test_list_has_only_used_groups_sorted_by_order_and_title():
    _, emit = _recorder()
    features = Features(emit)
    features.add(_feature(id="z", order=10, title="Яблуко"))
    features.add(_feature(id="second", order=20, title="Друга"))
    features.add(_feature(id="a", order=10, title="Альфа"))

    listed = features.list()

    assert listed["groups"] == [{"id": "memory", "title": "Memory",
                                 "order": 10}]
    assert [item["id"] for item in listed["features"]] == [
        "a", "z", "second"]


def test_a_broken_feature_does_not_hide_the_others():
    _, emit = _recorder()
    features = Features(emit)

    def broken() -> dict[str, object]:
        raise RuntimeError("boom")

    features.add(_feature(id="bad", read=broken))
    features.add(_feature(id="good", note="добре"))

    listed = features.list()
    bad, good = listed["features"]

    assert bad["state"] == "error"
    assert bad["note"] == "не вдалося прочитати"
    assert good["state"] == "ready"
    assert good["note"] == "добре"


async def test_an_action_updates_the_view_and_an_unknown_one_is_refused():
    events, emit = _recorder()
    features = Features(emit)
    number = {"value": 1}

    def read() -> dict[str, object]:
        return {"state": "ready", "note": str(number["value"]),
                "controls": []}

    async def write(name: str, value: object) -> None:
        if name != "bump":
            raise ValueError(f"unknown action: {name}")
        number["value"] += int(value)

    features.add(_feature(id="demo", read=read, write=write))

    answer = await features.act("demo", "bump", 2)

    assert answer["ok"] is True
    assert answer["feature"]["note"] == "3"
    assert events == [{"kind": "feature", "id": "demo", "state": "changed"}]
    with pytest.raises(ValueError):
        await features.act("demo", "nope", None)


async def test_background_work_runs_once_and_reports_both_ends():
    events, emit = _recorder()
    features = Features(emit)
    features.add(_feature(id="demo"))
    started, release = asyncio.Event(), asyncio.Event()

    async def work() -> None:
        started.set()
        await release.wait()

    assert features.start("demo", work) is True
    await started.wait()
    task = features._running["demo"]

    assert features.start("demo", work) is False
    assert features.list()["features"][0]["state"] == "running"

    release.set()
    await task

    assert task.done()
    assert [event["state"] for event in events] == ["running", "done"]


async def test_a_failure_is_a_note_until_the_next_success():
    _, emit = _recorder()
    features = Features(emit)
    features.add(_feature(id="demo"))

    async def boom() -> None:
        raise RuntimeError("зламалося")

    features.start("demo", boom)
    task = features._running["demo"]
    await task

    broken = features.list()["features"][0]
    assert broken["note"] == "зламалося"

    await features.act("demo", "anything", None)

    assert features.list()["features"][0]["note"] == ""


class _Brain:
    def __init__(self, tmp_path) -> None:
        self.settings = Settings(
            path=tmp_path / "config.toml", memory_dir=tmp_path / "memory")
        self.core = SimpleNamespace(
            state=SimpleNamespace(emit=lambda kind, **data: None))

    def _run_store(self):
        from heare.reactive.agent.run_store import RunStore

        store = getattr(self, "_runs", None)
        if store is None:
            store = RunStore(self.settings.memory_dir / "runs.sqlite")
            self._runs = store
        return store


@asynccontextmanager
async def _plugin_features(tmp_path, brain, names=("runs",)):
    from heare.jobs import JobScheduler, JobStore
    from heare.plugin_host import PluginHost
    from heare.kernel import Kernel
    from heare.kernel.adapters import AllowAll, MemoryBackend

    plugins = (
        Path(__file__).resolve().parents[2]
        / "packages" / "heare" / "heare" / "plugins"
    )
    root = tmp_path / "plugin-features"
    root.mkdir(exist_ok=True)
    for name in names:
        shutil.copytree(
            plugins / name,
            root / name,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
    services = {"settings": brain.settings}
    if "runs" in names:
        services["runs"] = brain._run_store()
    if "jobs" in names:
        services["jobs"] = JobScheduler(JobStore(tmp_path / "jobs.json"))
    kernel = Kernel(
        backend=MemoryBackend(), approver=AllowAll(), services=services)
    features = Features(brain.core.state.emit)
    host = PluginHost(kernel, features)
    try:
        await host.boot(plugins_dir=root)
        yield features
    finally:
        host.close()
        await kernel.stop()


async def test_the_first_slice_has_two_memory_features_and_the_run_tree(tmp_path):
    brain = _Brain(tmp_path)

    async with _plugin_features(
            tmp_path, brain, ("runs", "jobs", "role_models")) as features:
        listed = await asyncio.to_thread(features.list)

    assert [item["id"] for item in listed["features"]] == [
        "runs", "jobs", "role_models"]
    assert listed["groups"] == [
        {"id": "work", "title": "Work", "order": 20},
    ]


async def test_the_run_tree_shows_roles_states_and_children(tmp_path):
    from heare.reactive.agent.run_store import Run

    brain = _Brain(tmp_path)
    store = brain._run_store()
    store.start(
        Run(
            run_id="root",
            role="work",
            state="running",
            workspace="work",
            model_identity={"provider": "deepseek", "model": "deepseek-v4-pro"},
        ),
        now=10.0,
    )
    store.start(
        Run(
            run_id="w1",
            role="work",
            parent_run_id="root",
            workspace="worktree:/tmp/x",
        ),
        now=20.0,
    )
    store.finish(
        "w1",
        "done",
        {"summary": "fixed add", "files": [{"file": "calc.py"}]},
        now=21.0,
    )
    store.start(
        Run(
            run_id="s1",
            role="research",
            parent_run_id="root",
            workspace="read-only",
        ),
        now=22.0,
    )
    store.finish("s1", "failed", {"summary": "no answer"}, now=23.0)

    async with _plugin_features(tmp_path, brain, ("runs",)) as features:
        listed = await asyncio.to_thread(features.list)
    view = next(item for item in listed["features"] if item["id"] == "runs")

    assert view["group"] == "work" and view["order"] == 10
    assert view["title"] == "Runs"
    assert view["ui"] == "/features-ui/runs/runs.js"
    assert view["note"] == "Запусків: 3"
    assert len(view["runs"]) == 1  # the stored root holds the children
    root = view["runs"][0]
    assert root["role_label"] == "справа" and root["state"] == "running"
    assert root["model"] == "deepseek-v4-pro"
    assert root["at"] == 10.0
    children = {child["id"]: child for child in root["children"]}
    assert set(children) == {"w1", "s1"}
    assert children["w1"]["role_label"] == "справа"
    assert children["w1"]["workspace"] == "робоче дерево"
    assert children["w1"]["summary"] == "fixed add"
    assert children["w1"]["files"] == 1
    assert children["s1"]["role_label"] == "дослідник"
    assert children["s1"]["state_label"] == "не вдалося"


async def test_an_empty_run_tree_says_so(tmp_path):
    brain = _Brain(tmp_path)
    async with _plugin_features(tmp_path, brain, ("runs",)) as features:
        listed = await asyncio.to_thread(features.list)
    view = next(item for item in listed["features"] if item["id"] == "runs")

    assert view["note"] == "Запусків ще не було"
    assert view["runs"] == [] and view["empty"] == "Запусків ще не було"


async def test_the_logs_feature_shows_what_the_parts_reported(tmp_path):
    from heare import logs
    from heare.plugin_host import PluginHost
    from heare.kernel import Kernel
    from heare.kernel.adapters import MemoryBackend

    logs.RECENT.clear()
    logs.RECENT.add("stream", "eyes@mac", "warning", "the stream broke")
    logs.RECENT.add("skill", "eyes@mac", "error", "the camera is gone")
    plugin_dir = tmp_path / "plugins-logs"
    plugin_dir.mkdir()
    plugins = (
        Path(__file__).resolve().parents[2]
        / "packages" / "heare" / "heare" / "plugins"
    )
    shutil.copytree(plugins / "logs", plugin_dir / "logs")
    kernel = Kernel(backend=MemoryBackend())
    features = Features(lambda *a, **k: None)
    host = PluginHost(kernel, features)
    try:
        await host.boot(plugins_dir=plugin_dir)
        listed = await asyncio.to_thread(features.list)
        view = next(item for item in listed["features"] if item["id"] == "logs")

        assert view["group"] == "system" and view["order"] == 10
        assert (view["ui"] == "/features-ui/logs/logs.js"
                and view["css"] == "/features-ui/logs/logs.css")
        assert [line["kind"] for line in view["logs"]] == ["skill", "stream"]
        assert view["logs"][0] == {
            "kind": "skill", "part": "eyes@mac", "level": "error",
            "message": "the camera is gone", "at": view["logs"][0]["at"],
        }
        assert view["levels"]["warning"] and view["labels"]["part"]
        assert view["empty"] and view["note"]

        await features.act("logs", "clear", None)
        listed = await asyncio.to_thread(features.list)
        assert next(item for item in listed["features"]
                    if item["id"] == "logs")["logs"] == []
    finally:
        host.close()
        await kernel.stop()
        logs.RECENT.clear()


def test_feature_exposes_valid_ui_and_css_assets_and_rejects_traversal():
    _, emit = _recorder()
    features = Features(emit)

    async def noop(name: str, value: object) -> None: ...

    features.add(Feature(
        id="voice",
        title="Голос",
        about="Тест.",
        group="voice",
        order=10,
        read=lambda: {"state": "ready", "controls": []},
        write=noop,
        ui="voice.js",
        css="voice.css",
    ))

    item = features.list()["features"][0]
    assert item["ui"] == "/features-ui/voice.js"
    assert item["css"] == "/features-ui/voice.css"

    with pytest.raises(ValueError):
        Feature(
            id="bad_ui", title="Bad", about="", group="voice", order=1,
            read=lambda: {}, write=noop, ui="../evil.js",
        )
    with pytest.raises(ValueError):
        Feature(
            id="bad_css", title="Bad", about="", group="voice", order=1,
            read=lambda: {}, write=noop, css="voice.js",
        )


async def test_role_models_read_and_write_the_settings(tmp_path):
    brain = _Brain(tmp_path)
    async with _plugin_features(tmp_path, brain, ("role_models",)) as features:
        await features.act("role_models", "research_provider", "deepseek")
        assert brain.settings.research_provider == "deepseek"

        await features.act("role_models", "research_model", "deepseek-v4-pro")
        assert brain.settings.research_model == "deepseek-v4-pro"
        with pytest.raises(ValueError):
            await features.act("role_models", "research_model", "not-a-model")
        with pytest.raises(ValueError):
            await features.act("role_models", "research_provider", "nope")

        await features.act("role_models", "work_cost_cap", "0.25")
        assert brain.settings.work_cost_cap == 0.25
        with pytest.raises(ValueError):
            await features.act("role_models", "work_cost_cap", "-1")

        reset = await features.act("role_models", "reset", True)
    assert brain.settings.research_provider == ""
    assert brain.settings.research_model == ""
    assert brain.settings.work_cost_cap == 0.0
    names = [control["name"] for control in reset["feature"]["controls"]]
    assert names == [
        "work_provider", "work_model", "work_cost_cap",
        "research_provider", "research_model", "research_cost_cap",
        "reset",
    ]
    assert "Кожна роль" in reset["feature"]["note"]
