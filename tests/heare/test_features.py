"""The feature registry: what it lists, what an action changes, and the
work that outlives the request that started it."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from heare.config import Settings
from heare.features import Feature, Features, build_features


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
        self.reviewed = 0
        self.consolidated = 0

    def _run_store(self):
        from heare.reactive.agent.run_store import RunStore

        store = getattr(self, "_runs", None)
        if store is None:
            store = RunStore(self.settings.memory_dir / "runs.sqlite")
            self._runs = store
        return store

    async def review_once(self):
        from heare.brain import ReviewRun

        self.reviewed += 1
        return ReviewRun()

    async def consolidate_once(self) -> None:
        self.consolidated += 1


def test_the_first_slice_has_two_memory_features_and_the_run_tree(tmp_path):
    features = build_features(_Brain(tmp_path))

    listed = features.list()

    assert [item["id"] for item in listed["features"]] == [
        "review", "consolidation", "runs", "role_models", "executor", "logs"]
    assert listed["groups"] == [
        {"id": "memory", "title": "Memory", "order": 10},
        {"id": "work", "title": "Work", "order": 20},
        {"id": "system", "title": "System", "order": 30},
    ]
    review = listed["features"][0]
    assert review["title"] == "Daily review"
    assert review["group"] == "memory" and review["order"] == 10
    assert review["state"] == "ready" and review["note"] == "ще не було"
    assert [control["name"] for control in review["controls"]] == [
        "enabled", "hour", "run", "last"]
    hour = review["controls"][1]
    assert hour == {
        "kind": "slider", "name": "hour", "label": "hour", "value": 4,
        "min": 0, "max": 23, "step": 1, "unit": "h",
    }
    consolidation = listed["features"][1]
    assert consolidation["title"] == "Remembering"
    assert consolidation["note"] == "ще не було"
    assert [control["name"] for control in consolidation["controls"]] == [
        "run", "last"]


def test_the_run_tree_shows_roles_states_and_children(tmp_path):
    from heare.reactive.agent.run_store import Run

    brain = _Brain(tmp_path)
    store = brain._run_store()
    store.start(Run(run_id="root", role="orchestrator", state="running"), now=10.0)
    store.start(Run(run_id="w1", role="worker", parent_run_id="root",
                    workspace="worktree:/tmp/x"), now=20.0)
    store.finish("w1", "done", {"summary": "fixed add",
                                "files": [{"file": "calc.py"}]}, now=21.0)
    store.start(Run(run_id="s1", role="scout", parent_run_id="root",
                    workspace="read-only"), now=22.0)
    store.finish("s1", "failed", {"summary": "no answer"}, now=23.0)
    store.patch("root", step="looking",
                plan=[{"content": "find the bug", "status": "open"}])

    view = next(item for item in build_features(brain).list()["features"]
                if item["id"] == "runs")

    assert view["group"] == "work" and view["order"] == 10
    assert view["title"] == "Runs" and view["ui"] == "/features-ui/runs.js"
    assert view["note"] == "Запусків: 3"
    assert len(view["runs"]) == 1  # the stored root holds the children
    root = view["runs"][0]
    assert root["role_label"] == "оркестратор" and root["state"] == "running"
    assert root["step"] == "looking" and root["plan"][0]["content"] == "find the bug"
    children = {child["id"]: child for child in root["children"]}
    assert set(children) == {"w1", "s1"}
    assert children["w1"]["workspace"] == "робоче дерево"
    assert children["w1"]["summary"] == "fixed add"
    assert children["w1"]["files"] == 1
    assert children["s1"]["state_label"] == "не вдалося"


def test_an_empty_run_tree_says_so(tmp_path):
    view = next(item for item in build_features(_Brain(tmp_path)).list()["features"]
                if item["id"] == "runs")

    assert view["note"] == "Запусків ще не було"
    assert view["runs"] == [] and view["empty"] == "Запусків ще не було"


def test_the_logs_feature_shows_what_the_parts_reported(tmp_path):
    from heare import logs

    logs.RECENT.clear()
    logs.RECENT.add("stream", "eyes@mac", "warning", "the stream broke")
    logs.RECENT.add("skill", "eyes@mac", "error", "the camera is gone")
    try:
        view = next(item for item in build_features(_Brain(tmp_path)).list()["features"]
                    if item["id"] == "logs")
    finally:
        logs.RECENT.clear()

    assert view["group"] == "system" and view["order"] == 10
    assert view["ui"] == "/features-ui/logs.js" and view["css"] == "/features-ui/logs.css"
    assert [line["kind"] for line in view["logs"]] == ["skill", "stream"]
    assert view["logs"][0] == {
        "kind": "skill", "part": "eyes@mac", "level": "error",
        "message": "the camera is gone", "at": view["logs"][0]["at"],
    }
    assert view["levels"]["warning"] and view["labels"]["part"]
    assert view["empty"] and view["note"]

    assert next(item for item in build_features(_Brain(tmp_path)).list()["features"]
                if item["id"] == "logs")["logs"] == []


async def test_review_settings_are_validated_and_saved(tmp_path):
    brain = _Brain(tmp_path)
    features = build_features(brain)

    view = await features.act("review", "hour", "5")
    assert brain.settings.review_hour == 5
    assert view["feature"]["controls"][1]["value"] == 5

    off = await features.act("review", "enabled", False)
    assert brain.settings.review_enabled is False
    assert off["feature"]["state"] == "off"
    assert off["feature"]["note"] == "вимкнено"

    for bad in (True, 24, -1, 4.5, "x"):
        with pytest.raises(ValueError):
            await features.act("review", "hour", bad)
    with pytest.raises(ValueError):
        await features.act("review", "enabled", "true")


async def test_the_run_action_starts_the_shared_pass(tmp_path):
    brain = _Brain(tmp_path)
    features = build_features(brain)

    running = await features.act("review", "run", True)
    task = features._running["review"]
    assert running["feature"]["state"] == "running"
    await task

    running = await features.act("consolidation", "run", True)
    task = features._running["consolidation"]
    await task

    assert brain.reviewed == 1
    assert brain.consolidated == 1


async def test_a_failed_review_is_kept_as_a_note(tmp_path):
    from heare.memory.contracts import ReviewReport

    brain = _Brain(tmp_path)

    async def failed():
        from heare.brain import ReviewRun

        return ReviewRun(report=ReviewReport(error="model is down"))

    brain.review_once = failed
    features = build_features(brain)

    await features.act("review", "run", True)
    task = features._running["review"]
    await task

    assert features.list()["features"][0]["note"] == "model is down"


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


def test_build_features_discovers_modules_from_a_package(tmp_path, monkeypatch):
    pkg_dir = tmp_path / "custom_feats"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "alpha.py").write_text(
        "from heare.features import Feature\n"
        "def build(brain, features):\n"
        "    async def write(n, v): ...\n"
        "    return Feature(id='alpha', title='Alpha', about='', group='test', "
        "order=1, read=lambda: {'state': 'ready', 'controls': []}, write=write)\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    brain = _Brain(tmp_path)
    features = build_features(brain, package="custom_feats")
    assert features.has("alpha")


async def test_executor_reads_default_and_writes_the_choice(tmp_path):
    brain = _Brain(tmp_path)
    features = build_features(brain)

    view = next(item for item in features.list()["features"]
                if item["id"] == "executor")
    assert view["group"] == "work" and view["order"] == 30
    assert brain.settings.worker_executor == "native"
    control = view["controls"][0]
    assert control["kind"] == "choice" and control["value"] == "native"
    assert [option["value"] for option in control["options"]] == [
        "native", "omp"]

    changed = await features.act("executor", "worker_executor", "omp")
    assert brain.settings.worker_executor == "omp"
    assert changed["feature"]["controls"][0]["value"] == "omp"

    with pytest.raises(ValueError):
        await features.act("executor", "worker_executor", "other")


async def test_role_models_read_and_write_the_settings(tmp_path):
    brain = _Brain(tmp_path)
    features = build_features(brain)

    await features.act("role_models", "scout_provider", "deepseek")
    assert brain.settings.scout_provider == "deepseek"

    await features.act("role_models", "scout_model", "deepseek-v4-pro")
    assert brain.settings.scout_model == "deepseek-v4-pro"
    with pytest.raises(ValueError):
        await features.act("role_models", "scout_model", "not-a-model")
    with pytest.raises(ValueError):
        await features.act("role_models", "scout_provider", "nope")

    await features.act("role_models", "worker_cost_cap", "0.25")
    assert brain.settings.worker_cost_cap == 0.25
    with pytest.raises(ValueError):
        await features.act("role_models", "worker_cost_cap", "-1")

    await features.act("role_models", "reset_worker", True)
    reset = await features.act("role_models", "reset_scout", True)
    assert brain.settings.scout_provider == ""
    assert brain.settings.scout_model == ""
    names = [control["name"] for control in reset["feature"]["controls"]]
    assert "orchestrator_provider" in names and "worker_cost_cap" in names
    assert "Кожна роль" in reset["feature"]["note"]
