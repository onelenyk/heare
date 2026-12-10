"""Which child runs are alive, and how to stop a whole branch of the tree.

A run's loop is an asyncio task in this process. The registry remembers it
under the run id, so «стоп» can cancel the parent and every descendant, not
just the task the person can see.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from heare.reactive.agent.run_store import TERMINAL, RunStore

logger = logging.getLogger("heare.runs")

_TASKS: dict[str, asyncio.Task[Any]] = {}


def register(run_id: str, task: asyncio.Task[Any]) -> None:
    """Remember the task that runs this node."""
    _TASKS[run_id] = task


def forget(run_id: str) -> None:
    _TASKS.pop(run_id, None)


def _descendants(store: RunStore, run_id: str) -> list[str]:
    found: list[str] = []
    stack = [run_id]
    while stack:
        for child in store.children(stack.pop()):
            if child.run_id in found:
                continue
            found.append(child.run_id)
            stack.append(child.run_id)
    return found


def _stop(store: RunStore, ids: list[str]) -> int:
    cancelled = 0
    for run_id in ids:
        run = store.get(run_id)
        if run is not None and run.state not in TERMINAL:
            store.finish(run_id, "stopped")
        task = _TASKS.pop(run_id, None)
        if task is not None and not task.done():
            task.cancel()
            cancelled += 1
    return cancelled


def stop_run(store: RunStore, run_id: str, *, include_self: bool = True) -> int:
    """Cancel a node and its descendants; a child stops only itself."""
    ids = ([run_id] if include_self else []) + _descendants(store, run_id)
    return _stop(store, ids)


def stop_all(store: RunStore) -> int:
    """Cancel every live child run in this process; «стоп» means stop."""
    return _stop(store, list(_TASKS))
