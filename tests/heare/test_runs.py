"""The flat RunStore journal."""

from __future__ import annotations

from heare.reactive.agent.run_store import Run, RunStore


def test_a_root_run_has_no_children_and_a_child_names_its_parent(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    store.start(Run(run_id="root", role="work", state="running"))
    store.start(Run(run_id="analyst-1", role="analyst", parent_run_id="root",
                    state="running"))

    assert store.children("root")[0].run_id == "analyst-1"
    assert store.children("analyst-1") == []
    store.finish("analyst-1", "done", {"summary": "ok"})
    finished = store.get("analyst-1")
    assert finished is not None
    assert finished.state == "done"
    assert finished.finished_at is not None
    assert finished.result == {"summary": "ok"}


def test_recovery_interrupts_a_run_whose_heartbeat_is_stale(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    store.start(Run(run_id="root", role="work", state="running"), now=100.0)
    store.start(Run(run_id="live", role="analyst", state="running"), now=100.0)
    store.heartbeat("live", now=200.0)

    failed = store.recover(stale_after=50.0, now=220.0)
    assert failed == ["root"]
    assert store.get("root").state == "interrupted"
    assert store.get("live").state == "running"


def test_git_changes_ignore_caches_and_bytecode(tmp_path):
    import subprocess

    from heare.reach.git import git_changes

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("x = 1\n")
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=Eval", "-c", "user.email=eval@example.com",
                  "commit", "-q", "-m", "seed"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (repo / "calc.py").write_text("x = 2\n")
    (repo / "__pycache__").mkdir()
    (repo / "__pycache__" / "calc.pyc").write_bytes(b"\0binary")
    (repo / "libfoo.so").write_bytes(b"\0binary")
    (repo / "loose.pyc").write_bytes(b"\0binary")

    assert [item["file"] for item in git_changes(repo)] == ["calc.py"]


def test_a_dead_brain_run_is_interrupted_when_the_store_is_first_used(tmp_path):
    from types import SimpleNamespace

    from heare.brain import Brain

    store = RunStore(tmp_path / "runs.sqlite")
    store.start(Run(run_id="orphan", role="work", state="running"), now=0.0)

    brain = Brain.__new__(Brain)
    brain.settings = SimpleNamespace(memory_dir=str(tmp_path))
    recovered = brain._run_store()

    assert recovered.get("orphan").state == "interrupted"
    assert brain._run_store() is recovered


def test_a_finished_run_is_not_recovered_as_failed(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    store.start(Run(run_id="done", role="work", state="running"), now=100.0)
    store.finish("done", "done", {"summary": "ok"}, now=101.0)

    assert store.recover(stale_after=1.0, now=999.0) == []
    assert store.get("done").state == "done"


def test_recent_lists_the_last_moved_runs_and_notifies_listeners(tmp_path):
    seen: list[int] = []
    extra: list[int] = []
    store = RunStore(tmp_path / "runs.sqlite", notify=lambda: seen.append(1))
    unsub = store.on_change(lambda: extra.append(1))
    store.start(Run(run_id="a", role="analyst"), now=1.0)
    store.start(Run(run_id="b", role="work"), now=2.0)
    store.heartbeat("a", now=3.0)

    assert [run.run_id for run in store.recent(2)] == ["a", "b"]
    assert len(seen) == 2  # started twice; a heartbeat is not a new state
    assert len(extra) == 2

    unsub()
    store.finish("b", "done", {"summary": "ok"}, now=4.0)
    assert len(seen) == 3
    assert len(extra) == 2

    store.close()
    store.finish("a", "done", {"summary": "ok"}, now=5.0)
    assert len(seen) == 3
