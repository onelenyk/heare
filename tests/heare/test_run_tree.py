"""Stopping a run branch: the parent takes its descendants, a child only itself."""

from __future__ import annotations

import asyncio

import pytest

from heare.reactive.agent.run_store import Run, RunStore
from heare.reactive.agent.run_tree import forget, register, stop_all, stop_run


def _tree(tmp_path) -> RunStore:
    store = RunStore(tmp_path / "runs.sqlite")
    store.start(Run(run_id="root", role="orchestrator"))
    store.start(Run(run_id="parent", role="scout", parent_run_id="root", depth=1))
    store.start(Run(run_id="child", role="scout", parent_run_id="parent", depth=2))
    store.start(Run(run_id="other", role="scout", parent_run_id="root", depth=1))
    return store


@pytest.mark.asyncio
async def test_stopping_a_parent_cancels_its_descendants(tmp_path):
    store = _tree(tmp_path)
    tasks = {
        name: asyncio.create_task(asyncio.sleep(30), name=name)
        for name in ("parent", "child", "other")
    }
    for name, task in tasks.items():
        register(name, task)
    try:
        assert stop_run(store, "parent") == 2  # parent and its child
        done = await asyncio.gather(*tasks.values(), return_exceptions=True)
        assert isinstance(done[0], asyncio.CancelledError)
        assert isinstance(done[1], asyncio.CancelledError)
        assert done[2] is None  # the sibling branch keeps running
        assert store.get("parent").state == "stopped"
        assert store.get("child").state == "stopped"
        assert store.get("other").state == "running"
    finally:
        tasks["other"].cancel()
        await asyncio.gather(tasks["other"], return_exceptions=True)
        for name in tasks:
            forget(name)


@pytest.mark.asyncio
async def test_stopping_a_child_leaves_the_parent(tmp_path):
    store = _tree(tmp_path)
    task = asyncio.create_task(asyncio.sleep(30))
    register("child", task)
    try:
        assert stop_run(store, "child") == 1
        await asyncio.gather(task, return_exceptions=True)
        assert store.get("child").state == "stopped"
        assert store.get("parent").state == "running"
    finally:
        forget("child")


@pytest.mark.asyncio
async def test_stop_all_takes_every_live_child(tmp_path):
    store = _tree(tmp_path)
    tasks = [asyncio.create_task(asyncio.sleep(30)) for _ in range(3)]
    for run_id, task in zip(("parent", "child", "other"), tasks):
        register(run_id, task)
    try:
        assert stop_all(store) == 3
        await asyncio.gather(*tasks, return_exceptions=True)
        assert all(store.get(name).state == "stopped"
                   for name in ("parent", "child", "other"))
    finally:
        for name in ("parent", "child", "other"):
            forget(name)


@pytest.mark.asyncio
async def test_a_finished_run_stays_finished(tmp_path):
    store = _tree(tmp_path)
    store.finish("child", "done", {"summary": "ready"})
    task = asyncio.create_task(asyncio.sleep(30))
    register("parent", task)
    try:
        stop_run(store, "parent")
        await asyncio.gather(task, return_exceptions=True)
        assert store.get("child").state == "done"
        assert store.get("parent").state == "stopped"
    finally:
        forget("parent")
