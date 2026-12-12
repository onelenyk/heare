"""M0 contracts and the Run tree/lease store."""

from __future__ import annotations

from heare.reactive.agent.contracts import (
    AgentResult,
    Budget,
    MAX_ROOT_RUNS,
    MAX_ROOT_STEPS,
    TaskBrief,
)
from heare.reactive.agent.run_store import Run, RunStore


def test_task_brief_and_result_round_trip():
    brief = TaskBrief(role="scout", goal="find add", budget=Budget(steps=3),
                      parent_run_id="root")
    assert TaskBrief.from_dict(brief.to_dict()) == brief

    result = AgentResult(role="scout", summary="found")
    assert AgentResult.from_dict(result.to_dict()) == result


def test_a_root_run_has_no_children_and_a_child_names_its_parent(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    store.start(Run(run_id="root", role="orchestrator", state="running"))
    store.start(Run(run_id="scout-1", role="scout", parent_run_id="root",
                    state="running"))

    assert store.children("root")[0].run_id == "scout-1"
    assert store.children("scout-1") == []
    store.finish("scout-1", "done", {"summary": "ok"})
    assert store.get("scout-1").state == "done"


def test_recovery_interrupts_a_run_whose_lease_is_stale(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    store.start(Run(run_id="root", role="orchestrator", state="running"), now=100.0)
    store.start(Run(run_id="live", role="scout", state="running"), now=100.0)
    store.heartbeat("live", now=200.0)

    failed = store.recover(stale_after=50.0, now=220.0)
    assert failed == ["root"]
    assert store.get("root").state == "interrupted"
    assert store.get("live").state == "running"


def test_a_root_never_seeds_more_than_the_ceiling(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    store.ensure_root("huge", steps=10**6, runs=10**6)

    assert store.remaining("huge") == {"steps": MAX_ROOT_STEPS, "runs": MAX_ROOT_RUNS}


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
    store.start(Run(run_id="orphan", role="worker", state="running"), now=0.0)

    brain = Brain.__new__(Brain)
    brain.settings = SimpleNamespace(memory_dir=str(tmp_path))
    recovered = brain._run_store()

    assert recovered.get("orphan").state == "interrupted"
    assert brain._run_store() is recovered


def test_a_finished_run_is_not_recovered_as_failed(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    store.start(Run(run_id="done", role="worker", state="running"), now=100.0)
    store.finish("done", "done", {"summary": "ok"}, now=101.0)

    assert store.recover(stale_after=1.0, now=999.0) == []
    assert store.get("done").state == "done"


def test_recent_lists_the_last_moved_runs_and_notifies_the_page(tmp_path):
    seen: list[int] = []
    store = RunStore(tmp_path / "runs.sqlite", notify=lambda: seen.append(1))
    store.start(Run(run_id="a", role="scout"), now=1.0)
    store.start(Run(run_id="b", role="worker"), now=2.0)
    store.heartbeat("a", now=3.0)

    assert [run.run_id for run in store.recent(2)] == ["a", "b"]
    assert len(seen) == 2  # started twice; a heartbeat is not a new state
