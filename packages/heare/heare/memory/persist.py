"""The spine's memory of what was said, in the same DB the daemon uses.

`~/.heare/heare.db` is owned by `src/store/storage.py`'s `TranscriptStore`,
which talks to it via `aiosqlite` because the audio pipeline must never
block on disk. The spine has no such pipeline to protect: its contract
calls for plain synchronous methods a conductor can dispatch through
`asyncio.to_thread`. Mixing an aiosqlite connection (bound to whichever
event loop created it) into a thread-pool caller is the kind of thing
that works in a demo and deadlocks in production, so this module opens
its own stdlib `sqlite3` connection instead — same file, same schema,
same WAL mode, just a different (synchronous) door into it.

"Same schema" is not a suggestion: `SCHEMA` and `SCHEMA_VERSION` are
imported straight from storage.py rather than retyped here, so the two
modules can never drift into competing table definitions. Every access
to the connection is taken under a lock, since a shared `sqlite3.Connection`
handed to a thread pool has no other guarantee that two turns won't
interleave their writes.

`transcripts.turn_id` and the `turns` table itself have existed in the
schema since schema v8 but nothing ever wrote to them (`turns` was empty,
`transcripts.turn_id` was always NULL) — the daemon logs transcripts as a
flat stream with no turn grouping. The spine's `TurnAssembler`
(src/spine/turn.py) is the first thing in this codebase that actually
knows where one user turn ends and the next begins, so this is the first
code to make those columns real.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, TypeVar

from heare.memory import db
from heare.memory.storage import (
    SCHEMA,
    SCHEMA_VERSION,
    TRANSCRIPTS_FTS_SCHEMA,
    TRANSCRIPTS_TURN_INDEX,
)

logger = logging.getLogger("heare.memory.persist")

T = TypeVar("T")

# What `transcripts.source` says about a line. The column already held
# "voice" and "typed" from the old engine; these are the spine's two, and
# the distinction is the whole retention policy: one is a conversation,
# the other is the room.
ADDRESSED = "voice"  # said to the assistant, and answered — kept
OVERHEARD = "overheard"  # said near it, never a turn — expires

# Map loop sources to stored source values. This translation layer keeps
# the mapping (mic, dashboard, etc.) in one place and the persist module
# free to change without touching the loop's turn boundaries.
SOURCE_MAP = {
    "mic": "voice",        # microphone input
    "dashboard": "typed",  # dashboard text box
    "hands": "hands",      # worker result
}
# Values that are already in their stored form. The defaults of
# log_user_turn / log_agent_reply are "voice", so a caller that passes
# nothing must land here — not fall through to "other", which is what the
# first version of this map did to every call without a source.
STORED_SOURCES = frozenset({"voice", "typed", "hands", "other"})


def _normalize_source(source: str) -> str:
    """Map a loop source to the value kept in ``transcripts.source``.

    ``mic`` → ``voice``, ``dashboard`` → ``typed``; stored values pass
    through; ``initiative`` with or without a kind (``initiative:reminder``)
    is kept as given, because the kind is what the dashboard shows as the
    reason the assistant spoke on its own. Anything else is ``other``.
    """
    source = (source or "").strip()
    if source in SOURCE_MAP:
        return SOURCE_MAP[source]
    if source in STORED_SOURCES:
        return source
    if source == "initiative" or source.startswith("initiative:"):
        return source
    return "other"

# How a `delegate` result re-enters the conversation: as a user turn
# carrying `src.agent.hands.RESULT_PREFIX`. Those rows have
# `agent_spoken = 0` and are therefore indistinguishable from something
# the person said — searchable, and read back as «ти казав» followed by
# an instruction addressed to the model. Filtered out of search by their
# first word rather than imported from `hands`, which drags the sixty-
# tool surface into a module that deliberately imports almost nothing.
WORKER_RESULT_MARK = "[work result]"
# The mark before 27 October 2026; old rows still carry it.
OLD_RESULT_MARK = "[результат роботи]"

# How much a mention in the last month outranks an older one of equal
# textual quality. bm25 alone answers «що я казав про таймаут» with
# whichever line happened to be shortest; asked out loud, the question
# almost always means the most recent time.
RECENCY_WINDOW_S = 30 * 24 * 3600.0
RECENCY_WEIGHT = 0.5

# SQLite's default limit is 999 bound parameters; a forget can name more
# lines than that over a year of conversation, so delete in chunks.
_FORGET_CHUNK = 500

# The one table the spine owns alone. It is NOT in storage.py's SCHEMA and
# does NOT bump SCHEMA_VERSION: storage.py's `_check_schema_version` refuses
# to open a DB whose recorded version is *newer* than the code opening it,
# so raising the shared version to 9 here would make the same ~/.heare/heare.db
# unopenable by the pipecat store (still compiled against 8) — a rollback to
# `engine = "pipecat"` would then fail to boot. A plain additive
# CREATE TABLE IF NOT EXISTS is invisible to every reader that does not ask
# for it, needs no migration, and leaves the shared version alone.
ROLE_SESSIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS role_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_name TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT '',
    started_ts REAL NOT NULL,
    ended_ts REAL,                       -- NULL = still live
    artifact_path TEXT,
    turn_ids TEXT NOT NULL DEFAULT '[]', -- JSON array of turns.id
    status TEXT NOT NULL DEFAULT 'live'  -- 'live' | 'done' | 'interrupted'
);
CREATE INDEX IF NOT EXISTS idx_role_sessions_live
    ON role_sessions(ended_ts);
"""

# The durable link between a journal event and the row it became. The
# journal is written first, the row second; a process killed between the
# two leaves the event here without a row, and the next `Book` replays
# it. The id is the journal's, so a replay after a successful insert is
# a no-op rather than a duplicate turn. Spine-only, like
# ROLE_SESSIONS_SCHEMA, and for the same reason: additive and invisible
# to the shared schema version.
JOURNAL_APPLIED_SCHEMA = """
CREATE TABLE IF NOT EXISTS journal_applied (
    event_id TEXT PRIMARY KEY,
    turn_id INTEGER NOT NULL,
    applied_ts REAL NOT NULL
);
"""

# Events a DB upgrade found already in the rows but with no journal_applied
# row to say so: a release before this table wrote the turn and the event
# without linking them. The new reconcile anchor re-reads the newest day
# file, so those events need a marker that makes the re-read a no-op
# exactly as journal_applied does for the rest. Spine-only and additive,
# like the two tables above.
JOURNAL_SEEN_SCHEMA = """
CREATE TABLE IF NOT EXISTS journal_seen (
    event_id TEXT PRIMARY KEY,
    seen_ts REAL NOT NULL
);
"""

# Where the first replay starts. A DB that already holds turns and has
# no marker predates this table; its journal is already in the rows, so
# the marker is set to the journal's end instead of replaying history
# into duplicates.
JOURNAL_BASELINE_KEY = "journal_reconcile_from"


class SpinePersistence:
    """The spine's memory of what was said — same DB as the daemon."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # check_same_thread=False: the conductor calls these methods via
        # asyncio.to_thread, which may run different calls on different
        # worker threads over the lifetime of this object. self._lock
        # (held for the duration of every method below) is what keeps
        # that safe, not this flag alone.
        self._conn = db.connect(self.db_path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        # Reuses storage.py's own schema script verbatim (see module
        # docstring) — idempotent, so this is safe whether the DB is
        # brand new or already at schema v8.
        self._conn.executescript(SCHEMA)
        self._ensure_transcripts_turn_index()
        # Additive, spine-only (see ROLE_SESSIONS_SCHEMA): executed the same
        # way — one idempotent script, right after the shared one.
        self._conn.executescript(ROLE_SESSIONS_SCHEMA)
        self._conn.executescript(JOURNAL_APPLIED_SCHEMA)
        self._conn.executescript(JOURNAL_SEEN_SCHEMA)
        self._conn.commit()
        self._ensure_schema_version_row()
        self.fts_health = False
        self.fts_rebuilds = 0
        self.fts_ready = self._ensure_transcripts_fts()

    def _ensure_transcripts_turn_index(self) -> None:
        columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(transcripts)")
        }
        if "turn_id" in columns:
            self._conn.execute(TRANSCRIPTS_TURN_INDEX)

    def _ensure_schema_version_row(self) -> None:
        """Mirror storage.py's `_check_schema_version` for a fresh DB only.

        If a `meta.schema_version` row already exists, the daemon's own
        async migrations are the authority on it — this module never
        rewrites it, only fills it in the first time so a DB created by
        the spine alone (no daemon ever run) still self-describes.
        """
        cur = self._conn.execute(
            "SELECT value FROM meta WHERE key = ?", ("schema_version",)
        )
        if cur.fetchone() is None:
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?)",
                ("schema_version", str(SCHEMA_VERSION)),
            )
            self._conn.commit()

    def _ensure_transcripts_fts(self) -> bool:
        """Create the full-text index over transcripts, and fill it once.

        The triggers (see `TRANSCRIPTS_FTS_SCHEMA`) live in the database
        file, so once this has run every writer keeps the index current —
        including the daemon's async store, which never calls this. What
        no trigger can do is account for rows written *before* the index
        existed, and on this machine that is all 4 412 of them. Hence the
        one-time `rebuild`, marked done in `meta` rather than guessed at
        from a row count: an index that is legitimately empty must not
        rebuild itself on every start.

        Returns whether search is possible at all. A SQLite built without
        FTS5 costs the assistant this one verb and nothing else — the
        alternative, letting the failure out of `__init__`, costs it the
        ability to remember anything.
        """
        try:
            self._conn.executescript(TRANSCRIPTS_FTS_SCHEMA)
            cur = self._conn.execute(
                "SELECT value FROM meta WHERE key = ?", ("transcripts_fts",)
            )
            if cur.fetchone() is None:
                self._rebuild_transcripts_fts()
                logger.info(
                    "persist: indexed %d transcripts for search",
                    self._transcript_count(),
                )
            elif not self._fts_matches():
                # The marker says the index was built, but it no longer
                # holds the same rows: a dropped or half-written index
                # would otherwise answer every question with silence.
                logger.warning(
                    "persist: transcripts_fts is out of step; rebuilding"
                )
                self._rebuild_transcripts_fts()
            self._conn.commit()
            self.fts_health = self._fts_matches()
            return True
        except Exception:  # noqa: BLE001
            logger.exception("persist: no full-text index — search is off")
            self.fts_health = False
            return False

    def _transcript_count(self) -> int:
        row = self._conn.execute("SELECT count(*) FROM transcripts").fetchone()
        return int(row[0]) if row is not None else 0

    def _fts_matches(self) -> bool:
        """Whether the index holds the same number of rows as the table.

        An external-content FTS5 table answers ``count(*)`` from the
        content table, so it reports the right number even after its
        index was emptied. The ``_docsize`` shadow table holds one row
        per indexed document and is what actually tells the truth.
        """
        if self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            ("transcripts_fts_docsize",),
        ).fetchone() is not None:
            row = self._conn.execute(
                "SELECT count(*) FROM transcripts_fts_docsize"
            ).fetchone()
        else:
            row = self._conn.execute("SELECT count(*) FROM transcripts_fts").fetchone()
        indexed = int(row[0]) if row is not None else 0
        return indexed == self._transcript_count()

    def _rebuild_transcripts_fts(self) -> None:
        self._conn.execute(
            "INSERT INTO transcripts_fts(transcripts_fts) VALUES ('rebuild')"
        )
        self._conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            ("transcripts_fts", "built"),
        )
        self._conn.commit()
        self.fts_rebuilds += 1

    def search_health(self) -> bool:
        """Whether transcript search has a complete index right now.

        A broken index used to be indistinguishable from "nothing was
        ever said about that"; this is the flag the brain can read to
        tell the two apart. It is not wired to the API yet.
        """
        return self.fts_health

    def search_transcripts(
        self,
        match: str | None,
        *,
        since: float | None = None,
        until: float | None = None,
        include_room: bool = False,
        limit: int = 8,
        now: float | None = None,
    ) -> list[tuple[float, str, int]]:
        """Rows matching an FTS5 expression, best first. Never raises.

        `match=None` asks for the most recent rows in the range instead
        of a text match — «що я казав учора» is nothing but stopwords
        once «вчора» is taken out of it, and the honest answer to that
        is the day itself, not silence.

        The policy that decides `match`, the range and the wording lives
        in `src/spine/search.py`; this is the query and nothing else.
        """
        params: list[Any] = []
        where = []

        if match is not None:
            if not self.fts_ready:
                return []
            where.append("transcripts_fts MATCH ?")
            params.append(match)

        if not include_room:
            # NOT `source = 'voice'`: the column was added late and reads
            # NULL on every row written before it existed, which is most
            # of the database. Overheard speech is the thing being
            # excluded, so name that.
            where.append("(t.source IS NULL OR t.source != ?)")
            params.append(OVERHEARD)

        where.append("t.text NOT LIKE ? AND t.text NOT LIKE ?")
        params += [f"{WORKER_RESULT_MARK}%", f"{OLD_RESULT_MARK}%"]

        if since is not None:
            where.append("t.ts >= ?")
            params.append(since)
        if until is not None:
            where.append("t.ts < ?")
            params.append(until)

        if match is None:
            sql = (
                "SELECT t.ts, t.text, COALESCE(t.agent_spoken, 0) FROM transcripts t "
                f"WHERE {' AND '.join(where)} ORDER BY t.ts DESC LIMIT ?"
            )
        else:
            # bm25 is negative and more negative is better, so the sort is
            # ASC and a boost has to MULTIPLY by more than one. Written as
            # a subtraction — or with the `now` side left to
            # strftime('%%s') inside an f-string — it inverts and returns
            # the worst matches first, which is what memory search did for
            # months (see the comment on that ORDER BY). `now` is a bound
            # parameter here for exactly that reason.
            params.append(float(now or time.time()))
            sql = (
                "SELECT t.ts, t.text, COALESCE(t.agent_spoken, 0) "
                "FROM transcripts t JOIN transcripts_fts f ON t.id = f.rowid "
                f"WHERE {' AND '.join(where)} "
                f"ORDER BY rank * (1.0 + {RECENCY_WEIGHT} * "
                f"MAX(0.0, 1.0 - (? - t.ts) / {RECENCY_WINDOW_S})) ASC LIMIT ?"
            )
        params.append(int(limit))

        def run() -> list[tuple[float, str, int]]:
            with self._lock:
                cur = self._conn.execute(sql, params)
                return [(float(ts), str(text), int(spoken)) for ts, text, spoken in cur]

        try:
            return run()
        except sqlite3.OperationalError as exc:
            logger.exception("persist: search failed (non-fatal)")
            # A missing or corrupt index is repaired once and retried;
            # a malformed MATCH expression is not an index problem and
            # must not rebuild the whole thing for one bad query.
            if (
                match is not None
                and _looks_like_broken_index(exc)
                and self._repair_index()
            ):
                try:
                    return run()
                except Exception:  # noqa: BLE001
                    logger.exception("persist: search failed after rebuild")
            return []
        except Exception:  # noqa: BLE001
            logger.exception("persist: search failed (non-fatal)")
            self.fts_health = False
            return []

    def _repair_index(self) -> bool:
        with self._lock:
            try:
                self._rebuild_transcripts_fts()
                self.fts_ready = True
                self.fts_health = self._fts_matches()
                return self.fts_health
            except Exception:  # noqa: BLE001
                logger.exception("persist: the full-text index could not be rebuilt")
                self.fts_ready = False
                self.fts_health = False
                return False

    def reply_to(self, ts: float, within_s: float) -> tuple[float, str] | None:
        """What the assistant said back, if it answered soon enough.

        A matched user line is whatever Whisper made of the room. The
        reply to it is clean text about the same thing, written by the
        side that spells «Docker Compose» correctly — and because it
        spells it correctly, a search in the person's own words can
        never find it. Cyrillic «компоуз» and Latin «Compose» share no
        token, and FTS5 matches tokens.

        So the clean copy is not reached by searching for it. It is
        reached by asking what came next.
        """
        try:
            with self._lock:
                cur = self._conn.execute(
                    "SELECT ts, text FROM transcripts "
                    "WHERE agent_spoken = 1 AND ts > ? AND ts <= ? "
                    "AND text NOT LIKE ? AND text NOT LIKE ? ORDER BY ts LIMIT 1",
                    (ts, ts + within_s, f"{WORKER_RESULT_MARK}%", f"{OLD_RESULT_MARK}%"),
                )
                row = cur.fetchone()
        except Exception:  # noqa: BLE001
            logger.exception("persist: reply_to failed (non-fatal)")
            return None
        return (float(row[0]), str(row[1])) if row else None

    def _active_conversation_id(self) -> int:
        """Get-or-create the open (end_ts IS NULL) conversation.

        `turns.conversation_id` is NOT NULL, so every turn needs one.
        This mirrors storage.py's `get_active_conversation` /
        `start_conversation` pair (storage.py:494-533) as raw sync SQL —
        those methods are async (aiosqlite) and this module is
        deliberately synchronous, so reusing them directly isn't
        possible, but the read-then-insert logic and the table it
        touches are identical to the daemon's.
        """
        cur = self._conn.execute(
            "SELECT id FROM conversations WHERE end_ts IS NULL "
            "ORDER BY start_ts DESC LIMIT 1"
        )
        row = cur.fetchone()
        if row is not None:
            return int(row[0])
        cur = self._conn.execute(
            "INSERT INTO conversations (start_ts, mode) VALUES (?, ?)",
            (time.time(), "spine"),
        )
        assert cur.lastrowid is not None
        return cur.lastrowid

    def _write(self, work: Callable[[], T]) -> T:
        """One locked write, retried while another process holds the lock."""
        with self._lock:
            return db.retry_busy(work, on_retry=self._conn.rollback)

    def _applied_turn(self, journal_id: str) -> int | None:
        cur = self._conn.execute(
            "SELECT turn_id FROM journal_applied WHERE event_id = ?",
            (journal_id,),
        )
        row = cur.fetchone()
        return int(row[0]) if row is not None else None

    def _remember_applied(self, journal_id: str, turn_id: int, ts: float) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO journal_applied "
            "(event_id, turn_id, applied_ts) VALUES (?, ?, ?)",
            (journal_id, turn_id, ts),
        )

    def applied_turns(self) -> dict[str, int]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT event_id, turn_id FROM journal_applied"
            )
            return {str(event_id): int(turn_id) for event_id, turn_id in cur}

    def seen_events(self) -> set[str]:
        """Event ids an upgrade found already in the rows, without a turn
        of their own to record in journal_applied."""
        with self._lock:
            cur = self._conn.execute("SELECT event_id FROM journal_seen")
            return {str(event_id) for (event_id,) in cur}

    def mark_seen(self, event_ids: Iterable[str]) -> None:
        """Remember that these journal events are already in the rows.

        Written once, when a DB that predates journal_applied is first
        opened; from then on a reconcile from the start of a day file
        skips them instead of inserting their turns a second time.
        """
        wanted = sorted({ident for ident in event_ids if isinstance(ident, str)})
        if not wanted:
            return

        def work() -> None:
            now = time.time()
            self._conn.executemany(
                "INSERT OR IGNORE INTO journal_seen (event_id, seen_ts) "
                "VALUES (?, ?)",
                [(ident, now) for ident in wanted],
            )
            self._conn.commit()

        self._write(work)

    def has_turns(self) -> bool:
        with self._lock:
            cur = self._conn.execute("SELECT 1 FROM turns LIMIT 1")
            return cur.fetchone() is not None

    def journal_baseline(self) -> tuple[str | None, int] | None:
        with self._lock:
            cur = self._conn.execute(
                "SELECT value FROM meta WHERE key = ?", (JOURNAL_BASELINE_KEY,)
            )
            row = cur.fetchone()
        if row is None:
            return None
        try:
            saved = json.loads(row[0])
        except (TypeError, ValueError):
            return None
        if not isinstance(saved, dict):
            return None
        file = saved.get("file")
        offset = saved.get("offset")
        if file is not None and not isinstance(file, str):
            return None
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            return None
        return file, offset

    def remember_journal_baseline(self, file: str | None, offset: int) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                (JOURNAL_BASELINE_KEY, json.dumps({"file": file, "offset": offset})),
            )
            self._conn.commit()

    def log_user_turn(
        self,
        text: str,
        fragment_count: int = 1,
        source: str = "voice",
        *,
        journal_id: str | None = None,
        ts: float | None = None,
    ) -> int:
        """Insert the user turn: a transcripts row (mode='spine',
        agent_spoken=0) AND a turns row (aggregated_text=text,
        utterance_count=fragment_count, start_ts/end_ts=now), linking
        transcripts.turn_id to the new turn. Returns turn_id."""

        def work() -> int:
            if journal_id is not None:
                applied = self._applied_turn(journal_id)
                if applied is not None:
                    return applied
            now = time.time() if ts is None else ts
            conversation_id = self._active_conversation_id()
            cur = self._conn.execute(
                "INSERT INTO turns "
                "(conversation_id, start_ts, end_ts, aggregated_text, utterance_count) "
                "VALUES (?, ?, ?, ?, ?)",
                (conversation_id, now, now, text, fragment_count),
            )
            turn_id = cur.lastrowid
            assert turn_id is not None
            stored_source = _normalize_source(source)
            self._conn.execute(
                "INSERT INTO transcripts "
                "(ts, text, mode, agent_spoken, turn_id, source) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (now, text, "spine", 0, turn_id, stored_source),
            )
            if journal_id is not None:
                self._remember_applied(journal_id, turn_id, now)
            self._conn.commit()
            return turn_id

        return self._write(work)

    def log_agent_reply(
        self,
        text: str,
        turn_id: int,
        source: str = "voice",
        *,
        journal_id: str | None = None,
        ts: float | None = None,
    ) -> None:
        """Insert the reply as transcripts row (agent_spoken=1) with the
        same turn_id, and stamp turns.end_ts=now."""

        def work() -> None:
            if journal_id is not None and self._applied_turn(journal_id) is not None:
                return
            now = time.time() if ts is None else ts
            stored_source = _normalize_source(source)
            self._conn.execute(
                "INSERT INTO transcripts "
                "(ts, text, mode, agent_spoken, turn_id, source) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (now, text, "spine", 1, turn_id, stored_source),
            )
            self._conn.execute(
                "UPDATE turns SET end_ts = ? WHERE id = ?", (now, turn_id)
            )
            if journal_id is not None:
                self._remember_applied(journal_id, turn_id, now)
            self._conn.commit()

        self._write(work)

    def log_system_turn(
        self,
        text: str,
        source: str = "engine",
        *,
        journal_id: str | None = None,
        ts: float | None = None,
    ) -> int:
        """A message the assistant sent on its own — a reminder, a permission
        request — as a turn of its own, with no user side.

        It must be visible in ``recent_exchanges`` (the page and the live
        checks read that), but it must not be attached to the previous
        user turn: a reminder is not the answer to what the person said
        ten minutes ago.
        """

        def work() -> int:
            if journal_id is not None:
                applied = self._applied_turn(journal_id)
                if applied is not None:
                    return applied
            now = time.time() if ts is None else ts
            conversation_id = self._active_conversation_id()
            cur = self._conn.execute(
                "INSERT INTO turns "
                "(conversation_id, start_ts, end_ts, aggregated_text, "
                "utterance_count) VALUES (?, ?, ?, ?, ?)",
                (conversation_id, now, now, "", 0),
            )
            turn_id = cur.lastrowid
            assert turn_id is not None
            self._conn.execute(
                "INSERT INTO transcripts "
                "(ts, text, mode, agent_spoken, turn_id, source) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (now, text, "spine", 1, turn_id, _normalize_source(source)),
            )
            if journal_id is not None:
                self._remember_applied(journal_id, turn_id, now)
            self._conn.commit()
            return turn_id

        return self._write(work)

    def last_turn_times(self) -> dict[str, float | None]:
        """When anything was last said, and when the user last said it.

        How long the two of you have been quiet was known to nothing:
        the transcripts carry a timestamp per row, and no one had ever
        needed to ask them the question. It is one query, and it is the
        difference between a reply and a remark.
        """
        with self._lock:
            cur = self._conn.execute("SELECT MAX(ts) FROM transcripts")
            any_ts = (cur.fetchone() or [None])[0]
            cur = self._conn.execute(
                "SELECT MAX(ts) FROM transcripts WHERE agent_spoken = 0"
            )
            user_ts = (cur.fetchone() or [None])[0]
        return {"any": any_ts, "user": user_ts}

    # -- what was said near it, but not to it --------------------------
    #
    # The microphone already hears the room and Whisper already
    # transcribes all of it — the wake gate decides whether to *act*, not
    # whether to listen. Until now an unaddressed line was thrown away
    # after being heard and paid for, which is why "he heard everything"
    # was never true of the database.
    #
    # Kept apart rather than mixed in, because the two are not the same
    # kind of record. Addressed speech is a conversation and stays.
    # Overheard speech is working memory: it is marked, it is never a
    # turn, and it expires.

    def log_overheard(self, text: str) -> None:
        """Write down something said near it. Never raises.

        No `turns` row: a turn is one exchange, and nothing answered
        this. It lands in `transcripts` alone, marked, so every reader
        that does not ask for it does not see it.
        """
        text = (text or "").strip()
        if not text:
            return
        try:
            with self._lock:
                self._conn.execute(
                    "INSERT INTO transcripts "
                    "(ts, text, mode, agent_spoken, source) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (time.time(), text, "spine", 0, OVERHEARD),
                )
                self._conn.commit()
        except Exception:  # noqa: BLE001
            logger.exception("persist: could not keep an overheard line")

    def forget_overheard(self, *, before_ts: float) -> int:
        """Drop overheard lines older than a moment. Returns how many.

        This is the difference between working memory and a recording
        you forgot you were making. Addressed speech is never touched:
        that was a conversation, and deleting it would be deleting your
        own words.
        """
        try:
            with self._lock:
                cur = self._conn.execute(
                    "DELETE FROM transcripts WHERE source = ? AND ts < ?",
                    (OVERHEARD, before_ts),
                )
                self._conn.commit()
                return cur.rowcount or 0
        except Exception:  # noqa: BLE001
            logger.exception("persist: forgetting failed (non-fatal)")
            return 0

    def forget_overheard_since(self, *, after_ts: float) -> int:
        """Drop overheard lines *newer* than a moment — "forget the last
        hour". The other direction, and the one a person asks for out
        loud, usually about something that has just been said in the
        room by someone who did not know."""
        try:
            with self._lock:
                cur = self._conn.execute(
                    "DELETE FROM transcripts WHERE source = ? AND ts >= ?",
                    (OVERHEARD, after_ts),
                )
                self._conn.commit()
                return cur.rowcount or 0
        except Exception:  # noqa: BLE001
            logger.exception("persist: forgetting failed (non-fatal)")
            return 0

    def forget_texts(self, texts: Iterable[str]) -> int:
        """Delete transcripts rows whose text is exactly one of `texts`,
        and take the same words out of the turn they were aggregated into.

        Exact rather than a pattern or a fuzzy match: the caller is
        removing specific events whose text it has read, and a forget
        must not miss a row because of case folding or tokenisation.
        `turns.aggregated_text` can hold several fragments, so it is
        replaced rather than dropped: the row keeps its place in history,
        its words do not. The FTS triggers (see storage.py's
        TRANSCRIPTS_FTS_SCHEMA) keep the search index in step; when FTS5
        was unavailable there is no index to maintain.

        Returns how many transcripts rows were deleted. A failure is
        logged, rolled back and reported as zero, never raised —
        forgetting is a repair, not a reason to take the conversation
        down.
        """
        wanted = [text for text in texts if isinstance(text, str) and text]
        if not wanted:
            return 0
        def work() -> int:
            deleted = 0
            for start in range(0, len(wanted), _FORGET_CHUNK):
                chunk = wanted[start : start + _FORGET_CHUNK]
                marks = ", ".join("?" for _ in chunk)
                cur = self._conn.execute(
                    f"DELETE FROM transcripts WHERE text IN ({marks})",
                    chunk,
                )
                deleted += cur.rowcount or 0
                for text in chunk:
                    self._conn.execute(
                        "UPDATE turns SET aggregated_text ="
                        " TRIM(REPLACE(aggregated_text, ?, ''))"
                        " WHERE instr(aggregated_text, ?) > 0",
                        (text, text),
                    )
            self._conn.commit()
            return deleted

        try:
            return self._write(work)
        except Exception:  # noqa: BLE001
            logger.exception("persist: forgetting texts failed (non-fatal)")
            try:
                self._conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            return 0

    # -- where one conversation ends and the next begins ---------------
    #
    # Nothing had closed a conversation since 13 August: the code that
    # did lived in the engine deleted that day, and
    # `_active_conversation_id` only ever get-or-creates. So one row has
    # been open for nine days and holds every turn since — which makes
    # "what did we talk about" a question with exactly one answer, and
    # `summary` a field with nowhere to be written.
    #
    # A voice assistant has no hang-up, so the boundary can only be
    # silence. Long enough that a pause to think, or to go and look at
    # something, does not end anything.

    def close_idle_conversation(
        self, *, now: float, after_s: float
    ) -> tuple[int, list[tuple[int, str]]] | None:
        """End the open conversation if it has gone quiet, and hand back
        what was said in it.

        `end_ts` is the last thing said, not the moment this noticed.
        Stamping "now" would put the end of the conversation at whatever
        time a tick happened to run and make every gap look like part of
        it.

        Returns None when there is nothing open, when it is still warm,
        or when it holds nothing worth summarising.
        """
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, start_ts FROM conversations WHERE end_ts IS NULL "
                "ORDER BY start_ts DESC LIMIT 1"
            )
            row = cur.fetchone()
            if row is None:
                return None
            conversation_id, start_ts = int(row[0]), float(row[1])

            cur = self._conn.execute(
                "SELECT MAX(t.ts) FROM transcripts t JOIN turns tu "
                "ON t.turn_id = tu.id WHERE tu.conversation_id = ?",
                (conversation_id,),
            )
            last_ts = (cur.fetchone() or [None])[0]
            # An empty conversation is not stale, it is unused. Closing
            # it would leave a row with no turns and open another exactly
            # like it on the next word.
            if last_ts is None:
                return None
            if now - float(last_ts) < after_s:
                return None

            cur = self._conn.execute(
                "SELECT t.agent_spoken, t.text FROM transcripts t JOIN turns tu "
                "ON t.turn_id = tu.id WHERE tu.conversation_id = ? "
                "ORDER BY t.ts ASC",
                (conversation_id,),
            )
            said = [(int(a), str(text)) for a, text in cur.fetchall() if text]

            self._conn.execute(
                "UPDATE conversations SET end_ts = ? WHERE id = ?",
                (float(last_ts), conversation_id),
            )
            self._conn.commit()
            logger.info(
                "persist: conversation %d closed — %d lines over %d min",
                conversation_id,
                len(said),
                int(max(0.0, float(last_ts) - start_ts) / 60),
            )
            return conversation_id, said

    def save_summary(self, conversation_id: int, summary: str) -> None:
        """Two sentences about what it was. Written once, never over a
        summary that is already there."""
        with self._lock:
            self._conn.execute(
                "UPDATE conversations SET summary = ? "
                "WHERE id = ? AND (summary IS NULL OR summary = '')",
                (summary.strip(), conversation_id),
            )
            self._conn.commit()

    def recent_summaries(
        self, since_ts: float, limit: int = 40
    ) -> list[tuple[int, float, str]]:
        """Closed conversations that got a summary, oldest first.

        The whole point of writing summaries was that reading a week of
        talk turn by turn is too expensive to do on a hunch, and reading
        a dozen summaries is not. This is the reader that spends it.

        Conversations with an empty summary are left out rather than
        passed on blank: `summariser` deliberately writes nothing when
        there was nothing to compress, and a blank line among the
        numbered ones is a row the model can still cite as evidence.
        """
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, end_ts, summary FROM conversations "
                "WHERE end_ts IS NOT NULL AND end_ts >= ? "
                "AND summary IS NOT NULL AND TRIM(summary) != '' "
                "ORDER BY end_ts ASC LIMIT ?",
                (float(since_ts), int(limit)),
            )
            return [(int(row[0]), float(row[1]), str(row[2])) for row in cur.fetchall()]

    def recent_exchanges(self, n: int = 6) -> list[dict]:
        """Last n closed turns as [{"user": ..., "agent": ...}] oldest
        first, read via turn_id joins — for the prompt context."""
        with self._lock:
            cur = self._conn.execute(
                "SELECT t.turn_id, t.text, t.agent_spoken "
                "FROM transcripts t JOIN "
                "(SELECT id FROM turns ORDER BY id DESC LIMIT ?) AS recent "
                "ON recent.id = t.turn_id "
                "ORDER BY recent.id ASC, t.ts ASC",
                (n,),
            )
            exchanges: dict[int, dict] = {}
            for turn_id, text, agent_spoken in cur.fetchall():
                exchange = exchanges.setdefault(
                    int(turn_id), {"user": None, "agent": None}
                )
                if agent_spoken:
                    exchange["agent"] = text
                else:
                    exchange["user"] = text
            return list(exchanges.values())

    def list_sessions(self, limit: int = 10) -> list[dict]:
        """Recent conversations with message counts and last snippet."""
        with self._lock:
            cur = self._conn.execute(
                "SELECT COALESCE(u.conversation_id, 0) AS conv_id,"
                " MIN(t.ts) AS first_ts, MAX(t.ts) AS last_ts,"
                " COUNT(*) AS cnt, MIN(t.id) AS first_id, MAX(t.id) AS last_id"
                " FROM transcripts t"
                " LEFT JOIN turns u ON u.id = t.turn_id"
                " WHERE (t.source IS NULL OR t.source != ?)"
                " AND t.text NOT LIKE ? AND t.text NOT LIKE ?"
                " GROUP BY COALESCE(u.conversation_id, 0)"
                " ORDER BY last_ts DESC LIMIT ?",
                (OVERHEARD, f"{WORKER_RESULT_MARK}%", f"{OLD_RESULT_MARK}%", int(limit)),
            )
            rows = cur.fetchall()
            out: list[dict] = []
            for conv_id, first_ts, last_ts, cnt, first_id, last_id in rows:
                sample = self._conn.execute(
                    "SELECT text FROM transcripts WHERE id = ?", (last_id,)
                ).fetchone()
                out.append(
                    {
                        "session_id": int(conv_id) if conv_id is not None else 0,
                        "first_ts": float(first_ts or 0.0),
                        "last_ts": float(last_ts or 0.0),
                        "count": int(cnt or 0),
                        "first_message_id": int(first_id or 0),
                        "last_message_id": int(last_id or 0),
                        "preview": str(sample[0])[:160] if sample else "",
                    }
                )
            return out

    def messages_around(
        self,
        session_id: int,
        around_message_id: int,
        window: int = 5,
    ) -> list[dict]:
        """Return messages in ``[anchor - window, anchor + window]`` for a session."""
        win = max(int(window), 0)
        with self._lock:
            rows = self._conn.execute(
                "SELECT t.id, t.ts, t.text, COALESCE(t.agent_spoken, 0)"
                " FROM transcripts t"
                " LEFT JOIN turns u ON u.id = t.turn_id"
                " WHERE COALESCE(u.conversation_id, 0) = ?"
                " AND (t.source IS NULL OR t.source != ?)"
                " ORDER BY t.id ASC",
                (int(session_id), OVERHEARD),
            ).fetchall()
        if not rows:
            return []
        anchor_idx = 0
        for idx, row in enumerate(rows):
            if int(row[0]) >= int(around_message_id):
                anchor_idx = idx
                break
        else:
            anchor_idx = len(rows) - 1
        lo = max(0, anchor_idx - win)
        hi = min(len(rows), anchor_idx + win + 1)
        return [
            {
                "id": int(r[0]),
                "session_id": int(session_id),
                "ts": float(r[1]),
                "role": "assistant" if r[3] else "user",
                "text": str(r[2]),
            }
            for r in rows[lo:hi]
        ]

    def search_session_rows(
        self,
        match: str | None,
        *,
        since: float | None = None,
        until: float | None = None,
        limit: int = 10,
    ) -> list[dict]:
        """FTS5 or date-range search returning rows with message & session ids."""
        params: list[Any] = []
        where: list[str] = []
        if match is not None:
            if not self.fts_ready or not match.strip():
                return []
            where.append("transcripts_fts MATCH ?")
            params.append(match)
        where.append("(t.source IS NULL OR t.source != ?)")
        params.append(OVERHEARD)
        where.append("t.text NOT LIKE ? AND t.text NOT LIKE ?")
        params.extend([f"{WORKER_RESULT_MARK}%", f"{OLD_RESULT_MARK}%"])
        if since is not None:
            where.append("t.ts >= ?")
            params.append(float(since))
        if until is not None:
            where.append("t.ts < ?")
            params.append(float(until))
        if match is None:
            sql = (
                "SELECT t.id, COALESCE(u.conversation_id, 0), t.ts, t.text,"
                " COALESCE(t.agent_spoken, 0) FROM transcripts t"
                " LEFT JOIN turns u ON u.id = t.turn_id"
                f" WHERE {' AND '.join(where)} ORDER BY t.ts DESC LIMIT ?"
            )
        else:
            sql = (
                "SELECT t.id, COALESCE(u.conversation_id, 0), t.ts, t.text,"
                " COALESCE(t.agent_spoken, 0)"
                " FROM transcripts_fts JOIN transcripts t ON t.id = transcripts_fts.rowid"
                " LEFT JOIN turns u ON u.id = t.turn_id"
                f" WHERE {' AND '.join(where)} ORDER BY t.ts DESC LIMIT ?"
            )
        params.append(int(limit))
        try:
            with self._lock:
                rows = self._conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []
        return [
            {
                "id": int(r[0]),
                "session_id": int(r[1]),
                "ts": float(r[2]),
                "role": "assistant" if r[4] else "user",
                "text": str(r[3]),
            }
            for r in rows
        ]

    # -- role sessions -------------------------------------------------
    #
    # A role session is a meeting: it starts on a voice trigger and ends
    # on «закінчили», possibly an hour later. Held only in RoleManager's
    # memory it does not survive a daemon restart — the turns stay in the
    # DB as orphans and no artifact is ever built. These five methods are
    # the on-disk mirror of that session, so a restart can at least see
    # that a meeting was cut off instead of losing it in silence.

    def open_role_session(self, role_name: str, channel: str = "") -> int:
        """Record a session as live (ended_ts NULL). Returns its id."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO role_sessions "
                "(role_name, channel, started_ts, ended_ts, artifact_path, "
                " turn_ids, status) VALUES (?, ?, ?, NULL, NULL, '[]', 'live')",
                (role_name, channel or "", time.time()),
            )
            session_id = cur.lastrowid
            assert session_id is not None
            self._conn.commit()
            return session_id

    def note_role_turn(self, session_id: int, turn_id: int | None) -> None:
        """Append a persisted turn id to the session's JSON array.

        Read-modify-write rather than a child table: the array is the whole
        membership list, it is written once per turn (never per audio
        frame), and it is what makes a row self-contained for recovery.
        Duplicates are dropped so a retried write cannot double-count.
        """
        if turn_id is None:
            return
        with self._lock:
            cur = self._conn.execute(
                "SELECT turn_ids FROM role_sessions WHERE id = ?", (session_id,)
            )
            row = cur.fetchone()
            if row is None:
                return
            turn_ids = _decode_turn_ids(row[0])
            if turn_id in turn_ids:
                return
            turn_ids.append(int(turn_id))
            self._conn.execute(
                "UPDATE role_sessions SET turn_ids = ? WHERE id = ?",
                (json.dumps(turn_ids), session_id),
            )
            self._conn.commit()

    def close_role_session(
        self,
        session_id: int,
        artifact_path: str | None = None,
        status: str = "done",
    ) -> None:
        """Stamp ended_ts (so the session stops being live), the artifact
        path if one was written, and the final status."""
        with self._lock:
            self._conn.execute(
                "UPDATE role_sessions SET ended_ts = ?, artifact_path = ?, "
                "status = ? WHERE id = ?",
                (time.time(), artifact_path or None, status, session_id),
            )
            self._conn.commit()

    def set_role_session_artifact(self, session_id: int, artifact_path: str) -> None:
        """Attach the artifact file to an already-closed session.

        The path is only known after the caller has written the file, which
        happens after finish() has closed the row."""
        if not artifact_path:
            return
        with self._lock:
            self._conn.execute(
                "UPDATE role_sessions SET artifact_path = ? WHERE id = ?",
                (artifact_path, session_id),
            )
            self._conn.commit()

    def live_role_session(self) -> dict | None:
        """The session left open by a previous run, or None.

        Newest first: only one session can be live at a time, but a crash
        during close() could in principle leave two, and the most recent
        is the meeting the user was actually in.
        """
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, role_name, channel, started_ts, ended_ts, "
                "artifact_path, turn_ids, status FROM role_sessions "
                "WHERE ended_ts IS NULL ORDER BY id DESC LIMIT 1"
            )
            row = cur.fetchone()
            if row is None:
                return None
            return {
                "id": int(row[0]),
                "role_name": row[1],
                "channel": row[2],
                "started_ts": row[3],
                "ended_ts": row[4],
                "artifact_path": row[5],
                "turn_ids": _decode_turn_ids(row[6]),
                "status": row[7],
            }

    def role_session_turns(self, session_id: int) -> list[dict]:
        """The session's exchanges, oldest first — the material an
        artifact is built from. Same {"user", "agent"} shape as
        recent_exchanges, plus the turn id, and in the order the session
        recorded them (not the order the DB happens to return)."""
        with self._lock:
            cur = self._conn.execute(
                "SELECT turn_ids FROM role_sessions WHERE id = ?", (session_id,)
            )
            row = cur.fetchone()
            if row is None:
                return []
            turn_ids = _decode_turn_ids(row[0])

            exchanges: list[dict] = []
            for turn_id in turn_ids:
                cur = self._conn.execute(
                    "SELECT text, agent_spoken FROM transcripts "
                    "WHERE turn_id = ? ORDER BY ts ASC",
                    (turn_id,),
                )
                user_text: str | None = None
                agent_text: str | None = None
                for text, agent_spoken in cur.fetchall():
                    if agent_spoken:
                        agent_text = text
                    else:
                        user_text = text
                exchanges.append(
                    {"turn_id": turn_id, "user": user_text, "agent": agent_text}
                )
            return exchanges

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _looks_like_broken_index(exc: sqlite3.OperationalError) -> bool:
    text = str(exc).lower()
    return (
        "no such table" in text
        or "malformed" in text
        or "disk image" in text
        or "corrupt" in text
    )


def _decode_turn_ids(raw: str | None) -> list[int]:
    """Never let one malformed row cost a whole meeting."""
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [int(v) for v in value if isinstance(v, (int, float))]
