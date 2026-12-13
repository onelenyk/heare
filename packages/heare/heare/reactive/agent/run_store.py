"""A SQLite journal of active and completed runs.

The store records each run's state, timestamps, and compact result payload.
A run left ``running`` past its heartbeat window is marked ``interrupted`` by
recovery instead of being silently forgotten.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("heare.runs")

TERMINAL = frozenset({"done", "failed", "stopped", "partial", "interrupted"})

_RUN_FIELDS = frozenset({
    "run_id",
    "role",
    "parent_run_id",
    "state",
    "workspace",
    "executor",
    "model_identity",
    "started_at",
    "updated_at",
    "finished_at",
    "result",
})


@dataclass
class Run:
    run_id: str
    role: str
    parent_run_id: str = ""
    state: str = "running"
    workspace: str = "read-only"
    executor: str = "native"
    model_identity: dict[str, Any] = field(default_factory=dict)
    started_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    result: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _run(payload: str) -> Run:
    data = json.loads(payload)
    if "updated_at" not in data and "lease" in data:
        data["updated_at"] = data["lease"]
    if "started_at" not in data and "updated_at" in data:
        data["started_at"] = data["updated_at"]
    return Run(**{k: v for k, v in data.items() if k in _RUN_FIELDS})


class RunStore:
    def __init__(
        self,
        path: Path | str,
        *,
        notify: Callable[[], None] | None = None,
    ) -> None:
        self.path = str(path)
        self._notify = notify
        self._listeners: list[Callable[[], None]] = []

    def on_change(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register a listener called whenever a run starts or finishes."""
        if callback not in self._listeners:
            self._listeners.append(callback)

        def _unsubscribe() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return _unsubscribe

    def close(self) -> None:
        """Detach registered change listeners."""
        self._notify = None
        self._listeners.clear()

    def _changed(self) -> None:
        """Tell listeners a run moved; a listener's failure is not the run's."""
        callbacks: list[Callable[[], None]] = []
        if self._notify is not None:
            callbacks.append(self._notify)
        callbacks.extend(self._listeners)
        for cb in callbacks:
            try:
                cb()
            except Exception:  # noqa: BLE001 — a broken listener must not stop a run
                logger.exception("run store listener failed")

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        try:
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, "
                    "parent_run_id TEXT NOT NULL, payload TEXT NOT NULL, "
                    "updated_at REAL NOT NULL)"
                )
                cols = {
                    row[1]
                    for row in db.execute("PRAGMA table_info(runs)").fetchall()
                }
                if "updated_at" not in cols and "lease" in cols:
                    db.execute(
                        "ALTER TABLE runs RENAME COLUMN lease TO updated_at"
                    )
                yield db
        finally:
            db.close()

    def start(self, run: Run, *, now: float | None = None) -> Run:
        at = float(now if now is not None else time.time())
        run.started_at = at
        run.updated_at = at
        with self._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO runs"
                "(run_id, parent_run_id, payload, updated_at) VALUES (?,?,?,?)",
                (
                    run.run_id,
                    run.parent_run_id,
                    json.dumps(run.to_dict(), ensure_ascii=False),
                    run.updated_at,
                ),
            )
        self._changed()
        return run

    def heartbeat(self, run_id: str, *, now: float | None = None) -> None:
        at = float(now if now is not None else time.time())
        with self._db() as db:
            row = db.execute(
                "SELECT payload FROM runs WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None:
                return
            data = json.loads(row[0])
            data["updated_at"] = at
            db.execute(
                "UPDATE runs SET payload=?, updated_at=? WHERE run_id=?",
                (json.dumps(data, ensure_ascii=False), at, run_id),
            )

    def finish(
        self,
        run_id: str,
        state: str,
        result: dict[str, Any] | None = None,
        *,
        now: float | None = None,
    ) -> None:
        if state not in TERMINAL:
            raise ValueError(f"not a terminal run state: {state}")
        at = float(now if now is not None else time.time())
        with self._db() as db:
            row = db.execute(
                "SELECT payload FROM runs WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None:
                return
            data = json.loads(row[0])
            data["state"] = state
            data["updated_at"] = at
            data["finished_at"] = at
            if result is not None:
                data["result"] = result
            db.execute(
                "UPDATE runs SET payload=?, updated_at=? WHERE run_id=?",
                (json.dumps(data, ensure_ascii=False), at, run_id),
            )
        self._changed()

    def get(self, run_id: str) -> Run | None:
        with self._db() as db:
            row = db.execute(
                "SELECT payload FROM runs WHERE run_id=?", (run_id,)
            ).fetchone()
        return _run(row[0]) if row else None

    def children(self, parent_run_id: str) -> list[Run]:
        with self._db() as db:
            rows = db.execute(
                "SELECT payload FROM runs WHERE parent_run_id=? ORDER BY run_id",
                (parent_run_id,),
            ).fetchall()
        return [_run(row[0]) for row in rows]

    def recent(self, limit: int = 60) -> list[Run]:
        """The most recently updated runs, newest first."""
        with self._db() as db:
            rows = db.execute(
                "SELECT payload FROM runs ORDER BY updated_at DESC LIMIT ?",
                (max(0, int(limit)),),
            ).fetchall()
        return [_run(row[0]) for row in rows]

    def recover(
        self,
        *,
        stale_after: float = 120.0,
        now: float | None = None,
    ) -> list[str]:
        """Mark runs whose heartbeat is stale as interrupted; return their ids."""
        at = float(now if now is not None else time.time())
        cutoff = at - max(0.0, stale_after)
        failed: list[str] = []
        with self._db() as db:
            rows = db.execute(
                "SELECT run_id, payload FROM runs WHERE updated_at < ?",
                (cutoff,),
            ).fetchall()
            for run_id, payload in rows:
                data = json.loads(payload)
                if data.get("state") in TERMINAL:
                    continue
                data["state"] = "interrupted"
                data["updated_at"] = at
                data["finished_at"] = at
                data["result"] = {
                    "status": "interrupted",
                    "summary": "The process stopped before this run finished.",
                }
                db.execute(
                    "UPDATE runs SET payload=? WHERE run_id=?",
                    (json.dumps(data, ensure_ascii=False), run_id),
                )
                failed.append(str(run_id))
        return failed
