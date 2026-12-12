"""A JSON/SQLite journal of the Run tree, including leases.

The store is a control plane: it records each run's state, lease, usage and
the child's compact ``AgentResult`` (summary, files, patch), never the model
transcript or raw tool output. A run left ``running`` without a fresh lease
is marked ``interrupted`` by recovery instead of being silently forgotten.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from heare.reactive.agent.contracts import MAX_ROOT_RUNS, MAX_ROOT_STEPS

logger = logging.getLogger("heare.runs")

TERMINAL = frozenset({"done", "failed", "stopped", "partial", "interrupted"})


@dataclass
class Run:
    run_id: str
    role: str
    parent_run_id: str = ""
    root_run_id: str = ""
    depth: int = 0
    fingerprint: str = ""
    brief: dict[str, Any] = field(default_factory=dict)
    resumed_from: str = ""
    executor: str = "native"
    task_id: str = ""
    state: str = "running"
    workspace: str = "read-only"
    session: str = ""
    lease: float = field(default_factory=time.time)
    plan: list[dict[str, Any]] = field(default_factory=list)
    step: str = ""
    result: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    model_identity: dict[str, Any] = field(default_factory=dict)
    changes: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _run(payload: str) -> Run:
    data = json.loads(payload)
    data.setdefault("root_run_id", data.get("parent_run_id") or data["run_id"])
    data.setdefault("depth", 0)
    data.setdefault("fingerprint", "")
    data.setdefault("brief", {})
    data.setdefault("resumed_from", "")
    return Run(**data)


class RunStore:
    def __init__(self, path: Path | str, *,
                 notify: Callable[[], None] | None = None) -> None:
        self.path = str(path)
        self._notify = notify

    def _changed(self) -> None:
        """Tell the page a run moved; a listener's failure is not the run's."""
        if self._notify is None:
            return
        try:
            self._notify()
        except Exception:  # noqa: BLE001 — a broken listener must not stop a run
            logger.exception("run store listener failed")

    def _connect(self) -> sqlite3.Connection:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        db.execute(
            "CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, "
            "parent_run_id TEXT NOT NULL, payload TEXT NOT NULL, lease REAL NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS ledger (root_run_id TEXT PRIMARY KEY, "
            "steps_left INTEGER NOT NULL, runs_left INTEGER NOT NULL)"
        )
        return db

    def start(self, run: Run, *, now: float | None = None) -> Run:
        run.lease = float(now if now is not None else time.time())
        with self._connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO runs(run_id, parent_run_id, payload, lease) VALUES (?,?,?,?)",
                (run.run_id, run.parent_run_id, json.dumps(run.to_dict(), ensure_ascii=False),
                 run.lease),
            )
        self._changed()
        return run

    def heartbeat(self, run_id: str, *, now: float | None = None) -> None:
        with self._connect() as db:
            db.execute("UPDATE runs SET lease=? WHERE run_id=?",
                       (float(now if now is not None else time.time()), run_id))

    def finish(self, run_id: str, state: str, result: dict[str, Any] | None = None,
               *, now: float | None = None) -> None:
        if state not in TERMINAL:
            raise ValueError(f"not a terminal run state: {state}")
        with self._connect() as db:
            row = db.execute("SELECT payload FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                return
            data = json.loads(row[0])
            data["state"] = state
            data["lease"] = float(now if now is not None else time.time())
            if result is not None:
                data["result"] = result
            db.execute("UPDATE runs SET payload=?, lease=? WHERE run_id=?",
                       (json.dumps(data, ensure_ascii=False), data["lease"], run_id))
        self._changed()

    def patch(self, run_id: str, **fields: Any) -> None:
        """Change a live run's plan, step or usage without ending it."""
        with self._connect() as db:
            row = db.execute("SELECT payload FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                return
            data = json.loads(row[0])
            data.update(fields)
            data["lease"] = time.time()
            db.execute("UPDATE runs SET payload=?, lease=? WHERE run_id=?",
                       (json.dumps(data, ensure_ascii=False), data["lease"], run_id))
        self._changed()

    def get(self, run_id: str) -> Run | None:
        with self._connect() as db:
            row = db.execute("SELECT payload FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return _run(row[0]) if row else None

    def children(self, parent_run_id: str) -> list[Run]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT payload FROM runs WHERE parent_run_id=? ORDER BY run_id",
                (parent_run_id,),
            ).fetchall()
        return [_run(row[0]) for row in rows]

    def recent(self, limit: int = 60) -> list[Run]:
        """The runs whose lease moved last, newest first, for the page's tree."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT payload FROM runs ORDER BY lease DESC LIMIT ?",
                (max(0, int(limit)),),
            ).fetchall()
        return [_run(row[0]) for row in rows]

    def find(self, root: str, fingerprint: str, limit: int = 200) -> Run | None:
        """The newest run of a root with the same brief fingerprint."""
        if not fingerprint:
            return None
        for run in self.recent(limit=limit):
            if run.root_run_id == root and run.fingerprint == fingerprint:
                return run
        return None

    def remaining(self, root: str) -> dict[str, int]:
        """What a root's budget has left, for a resumed run."""
        with self._connect() as db:
            row = db.execute(
                "SELECT steps_left, runs_left FROM ledger WHERE root_run_id=?", (root,)
            ).fetchone()
        if row is None:
            return {}
        return {"steps": int(row[0]), "runs": int(row[1])}

    def ensure_root(self, root: str, *, steps: int = MAX_ROOT_STEPS,
                    runs: int = MAX_ROOT_RUNS) -> None:
        """Give a root run its one budget the first time a child asks.

        A root seeded before the ceiling existed may hold more; the second
        write pulls it back to the ceiling without ever raising a healthy root.
        """
        with self._connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO ledger(root_run_id, steps_left, runs_left) "
                "VALUES (?,?,?)", (root, max(1, int(steps)), max(1, int(runs))),
            )
            db.execute(
                "UPDATE ledger SET steps_left=MIN(steps_left, ?), "
                "runs_left=MIN(runs_left, ?) WHERE root_run_id=?",
                (MAX_ROOT_STEPS, MAX_ROOT_RUNS, root),
            )

    def reserve(self, root: str, steps: int) -> bool:
        """Take a child's steps and one run slot atomically; false when spent."""
        with self._connect() as db:
            taken = db.execute(
                "UPDATE ledger SET steps_left=steps_left-?, runs_left=runs_left-1 "
                "WHERE root_run_id=? AND steps_left>=? AND runs_left>0",
                (max(1, int(steps)), root, max(1, int(steps))),
            )
        return taken.rowcount == 1

    def recover(self, *, stale_after: float = 120.0,
                now: float | None = None) -> list[str]:
        """Mark runs whose lease is stale as interrupted; return their ids.

        Their brief is kept, so a WorkLoop can be started again from it.
        """
        at = float(now if now is not None else time.time())
        cutoff = at - max(0.0, stale_after)
        failed: list[str] = []
        with self._connect() as db:
            rows = db.execute(
                "SELECT run_id, payload FROM runs WHERE lease < ?", (cutoff,)
            ).fetchall()
            for run_id, payload in rows:
                data = json.loads(payload)
                if data.get("state") in TERMINAL:
                    continue
                data["state"] = "interrupted"
                data["result"] = {
                    "status": "interrupted",
                    "summary": "The process stopped before this run finished.",
                }
                db.execute("UPDATE runs SET payload=? WHERE run_id=?",
                           (json.dumps(data, ensure_ascii=False), run_id))
                failed.append(str(run_id))
        return failed
