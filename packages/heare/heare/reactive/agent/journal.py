"""A small durable journal for native work turns.

A brain or a native hand can die in the middle of a coding turn. The
journal does not pretend to resume an unknown model state; it leaves a
truthful record, marks a run interrupted on the next boot, and keeps the
paused-approval store separate so an approval can still be answered.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


class RunJournal:
    """SQLite-backed run states for one brain's reactive loop."""

    def __init__(self, path: Path | str) -> None:
        self.path = str(path)

    def _connect(self) -> sqlite3.Connection:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        db.execute(
            "CREATE TABLE IF NOT EXISTS runs ("
            "run_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, session_id TEXT NOT NULL, "
            "toolset TEXT, status TEXT NOT NULL, started REAL NOT NULL, updated REAL NOT NULL, "
            "detail TEXT NOT NULL DEFAULT '')"
        )
        return db

    def start(self, run_id: str, thread_id: str, session_id: str,
              toolset: str | None = None, detail: str = "") -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO runs(run_id, thread_id, session_id, toolset, status, started, updated, detail) "
                "VALUES (?,?,?,?, 'running', strftime('%s','now'), strftime('%s','now'), ?) "
                "ON CONFLICT(run_id) DO UPDATE SET status='running', updated=strftime('%s','now'), "
                "detail=excluded.detail",
                (run_id, thread_id, session_id, toolset, detail),
            )

    def update(self, run_id: str, *, status: str | None = None,
               detail: str | None = None) -> None:
        sets = ["updated=strftime('%s','now')"]
        args: list[Any] = []
        if status is not None:
            sets.append("status=?")
            args.append(status)
        if detail is not None:
            sets.append("detail=?")
            args.append(detail)
        args.append(run_id)
        try:
            with self._connect() as db:
                db.execute(f"UPDATE runs SET {', '.join(sets)} WHERE run_id=?", args)
        except sqlite3.Error:
            pass

    def recover(self) -> list[dict[str, Any]]:
        """Mark runs left running by a dead process as interrupted."""
        try:
            with self._connect() as db:
                rows = db.execute(
                    "SELECT run_id, thread_id, session_id, toolset, started, detail "
                    "FROM runs WHERE status='running' ORDER BY started"
                ).fetchall()
                db.execute(
                    "UPDATE runs SET status='interrupted', updated=strftime('%s','now') "
                    "WHERE status='running'"
                )
        except sqlite3.Error:
            return []
        return [
            {"run_id": row[0], "thread_id": row[1], "session_id": row[2],
             "toolset": row[3], "started": row[4], "detail": row[5]}
            for row in rows
        ]

    def get(self, run_id: str) -> dict[str, Any] | None:
        try:
            with self._connect() as db:
                row = db.execute(
                    "SELECT run_id, thread_id, session_id, toolset, status, started, updated, detail "
                    "FROM runs WHERE run_id=?", (run_id,)
                ).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        return dict(zip(
            ("run_id", "thread_id", "session_id", "toolset", "status",
             "started", "updated", "detail"), row,
        ))

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        try:
            with self._connect() as db:
                rows = db.execute(
                    "SELECT run_id, thread_id, session_id, toolset, status, started, updated, detail "
                    "FROM runs ORDER BY updated DESC LIMIT ?", (max(1, limit),)
                ).fetchall()
        except sqlite3.Error:
            return []
        return [dict(zip(
            ("run_id", "thread_id", "session_id", "toolset", "status",
             "started", "updated", "detail"), row,
        )) for row in rows]


def show(rows: list[dict[str, Any]]) -> str:
    """One line per recovered run, for a log or a card."""
    return json.dumps(rows, ensure_ascii=False, default=str)
