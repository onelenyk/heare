"""Cluster-mode adapters and profile configuration for Sasori Runtime."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
import uuid
from dataclasses import dataclass
from typing import Any, Literal

import redis
from langfuse import Langfuse
from psycopg_pool import ConnectionPool

logger = logging.getLogger(__name__)


def _escape_like(value: str) -> str:
    """Escape SQL LIKE/ILIKE wildcards (\\, %, _) for literal matching."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def compute_embedding(text: str, dims: int = 64) -> list[float]:
    """Compute a deterministic L2-normalized char-trigram projection into `dims` floats."""
    if dims <= 0:
        raise ValueError("dims must be positive")
    vec = [0.0] * dims
    normalized = " ".join(text.lower().split())
    if not normalized:
        return vec
    padded = f" {normalized} "
    trigrams = [padded[i : i + 3] for i in range(len(padded) - 2)] if len(padded) >= 3 else [padded]
    for trigram in trigrams:
        digest = hashlib.blake2b(trigram.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % dims
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        vec = [v / norm for v in vec]
    return vec


def _format_vector(vec: list[float]) -> str:
    """Format an embedding vector as a pgvector literal string."""
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"


@dataclass(frozen=True)
class RuntimeProfileConfig:
    """Configuration for Sasori runtime profile (lite vs cluster)."""

    profile: Literal["lite", "cluster"] = "lite"
    postgres_dsn: str = ""
    redis_url: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = ""

    @classmethod
    def from_env(cls) -> RuntimeProfileConfig:
        """Load runtime profile configuration from environment variables."""
        raw_profile = os.environ.get("SASORI_PROFILE", "lite").strip().lower()
        profile: Literal["lite", "cluster"] = "cluster" if raw_profile == "cluster" else "lite"
        return cls(
            profile=profile,
            postgres_dsn=os.environ.get("POSTGRES_DSN", "").strip(),
            redis_url=os.environ.get("REDIS_URL", "").strip(),
            langfuse_public_key=os.environ.get("LANGFUSE_PUBLIC_KEY", "").strip(),
            langfuse_secret_key=os.environ.get("LANGFUSE_SECRET_KEY", "").strip(),
            langfuse_host=os.environ.get("LANGFUSE_HOST", "").strip(),
        )


class PostgresStateStore:
    """Postgres-backed StateStorePort implementation with lazy connection pool."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self._lock = threading.Lock()
        self._pool: ConnectionPool | None = None
        self._schema_ready = False

    def _get_pool(self) -> ConnectionPool:
        if self._pool is not None and not self._pool.closed:
            return self._pool
        with self._lock:
            if self._pool is None or self._pool.closed:
                pool = ConnectionPool(self.dsn, min_size=1, max_size=8, open=False)
                pool.open(wait=True)
                self._pool = pool
            return self._pool

    def _create_schema(self, pool: ConnectionPool) -> None:
        with pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sasori_kv (
                    key TEXT PRIMARY KEY,
                    data JSONB NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )

    def _ensure_schema_if_needed(self) -> ConnectionPool:
        pool = self._get_pool()
        if not self._schema_ready:
            with self._lock:
                if not self._schema_ready:
                    self._create_schema(pool)
                    self._schema_ready = True
        return pool

    def ensure_schema(self) -> None:
        """Create the sasori_kv table if it does not yet exist."""
        pool = self._get_pool()
        with self._lock:
            self._create_schema(pool)
            self._schema_ready = True

    def load_json(self, key: str, default: dict[str, object]) -> dict[str, object]:
        """Load JSON state for key, returning a copy of default if absent."""
        pool = self._ensure_schema_if_needed()
        with pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute("SELECT data FROM sasori_kv WHERE key = %s", (key,))
            row = cur.fetchone()
        if row is None:
            return dict(default)
        raw = row[0]
        if isinstance(raw, dict):
            return dict(raw)
        loaded = json.loads(str(raw))
        return dict(loaded) if isinstance(loaded, dict) else dict(default)

    def save_json(self, key: str, data: dict[str, object]) -> None:
        """Persist JSON state for key into sasori_kv."""
        pool = self._ensure_schema_if_needed()
        with pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sasori_kv (key, data, updated_at)
                VALUES (%s, %s::jsonb, NOW())
                ON CONFLICT (key) DO UPDATE
                SET data = EXCLUDED.data, updated_at = NOW()
                """,
                (key, json.dumps(data)),
            )

    def close(self) -> None:
        """Close the underlying Postgres connection pool if open."""
        with self._lock:
            if self._pool is not None and not self._pool.closed:
                self._pool.close()
            self._pool = None
            self._schema_ready = False


class PgVectorMemoryAdapter:
    """Postgres/pgvector-backed MemoryPort implementation with lazy connection pool."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self._lock = threading.Lock()
        self._pool: ConnectionPool | None = None
        self._schema_ready = False

    def _get_pool(self) -> ConnectionPool:
        if self._pool is not None and not self._pool.closed:
            return self._pool
        with self._lock:
            if self._pool is None or self._pool.closed:
                pool = ConnectionPool(self.dsn, min_size=1, max_size=8, open=False)
                pool.open(wait=True)
                self._pool = pool
            return self._pool

    def _create_schema(self, pool: ConnectionPool) -> None:
        with pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sasori_memories (
                    id BIGSERIAL PRIMARY KEY,
                    text TEXT NOT NULL,
                    fault_class TEXT NOT NULL DEFAULT '',
                    embedding VECTOR(64),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            cur.execute(
                "ALTER TABLE sasori_memories ADD COLUMN IF NOT EXISTS embedding VECTOR(64)"
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sasori_lessons (
                    id BIGSERIAL PRIMARY KEY,
                    fault_class TEXT NOT NULL,
                    lesson TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE (fault_class, lesson)
                )
                """
            )

    def _ensure_schema_if_needed(self) -> ConnectionPool:
        pool = self._get_pool()
        if not self._schema_ready:
            with self._lock:
                if not self._schema_ready:
                    self._create_schema(pool)
                    self._schema_ready = True
        return pool

    def ensure_schema(self) -> None:
        """Create memory and lesson tables (and pgvector extension when available)."""
        pool = self._get_pool()
        with self._lock:
            self._create_schema(pool)
            self._schema_ready = True

    def recall(self, query: str, limit: int = 4) -> list[dict[str, object]]:
        """Recall matching episodic memories via vector similarity with tsvector/ILIKE fallback."""
        clean_query = query.strip()
        pool = self._ensure_schema_if_needed()
        with pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            if clean_query:
                query_vec = _format_vector(compute_embedding(clean_query))
                cur.execute(
                    """
                    SELECT id, text, created_at
                    FROM sasori_memories
                    WHERE embedding IS NOT NULL
                    ORDER BY
                        CASE
                            WHEN to_tsvector('english', text) @@ plainto_tsquery('english', %s)
                            THEN 0
                            ELSE 1
                        END,
                        embedding <=> %s::vector ASC,
                        id DESC
                    LIMIT %s
                    """,
                    (clean_query, query_vec, limit),
                )
                rows = cur.fetchall()
                if not rows:
                    cur.execute(
                        """
                        SELECT id, text, created_at
                        FROM sasori_memories
                        WHERE to_tsvector('english', text) @@ plainto_tsquery('english', %s)
                        ORDER BY id DESC
                        LIMIT %s
                        """,
                        (clean_query, limit),
                    )
                    rows = cur.fetchall()
                if not rows:
                    escaped_query = _escape_like(clean_query)
                    cur.execute(
                        """
                        SELECT id, text, created_at
                        FROM sasori_memories
                        WHERE text ILIKE %s ESCAPE '\\'
                        ORDER BY id DESC
                        LIMIT %s
                        """,
                        (f"%{escaped_query}%", limit),
                    )
                    rows = cur.fetchall()
            else:
                cur.execute(
                    """
                    SELECT id, text, created_at
                    FROM sasori_memories
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
                rows = cur.fetchall()
        return [
            {
                "id": int(row[0]),
                "text": str(row[1]),
                "created_at": row[2].isoformat() if hasattr(row[2], "isoformat") else str(row[2]),
            }
            for row in rows
        ]

    def record_lesson(self, fault_class: str, lesson: str) -> None:
        """Persist a fault-class lesson and mirror it into episodic memories."""
        memory_text = f"[{fault_class}] {lesson}"
        vec_str = _format_vector(compute_embedding(memory_text))
        pool = self._ensure_schema_if_needed()
        with pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sasori_lessons (fault_class, lesson)
                VALUES (%s, %s)
                ON CONFLICT (fault_class, lesson) DO NOTHING
                """,
                (fault_class, lesson),
            )
            cur.execute(
                """
                INSERT INTO sasori_memories (text, fault_class, embedding)
                VALUES (%s, %s, %s::vector)
                """,
                (memory_text, fault_class, vec_str),
            )

    def lessons_for(self, domain: str) -> list[str]:
        """Return recorded lessons matching a domain or fault-class prefix."""
        escaped_domain = _escape_like(domain)
        pool = self._ensure_schema_if_needed()
        with pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                SELECT lesson
                FROM sasori_lessons
                WHERE fault_class = %s OR fault_class LIKE %s ESCAPE '\\'
                ORDER BY id DESC
                LIMIT 10
                """,
                (domain, f"{escaped_domain}:%"),
            )
            rows = cur.fetchall()
        return [str(row[0]) for row in rows]

    def close(self) -> None:
        """Close the underlying Postgres connection pool if open."""
        with self._lock:
            if self._pool is not None and not self._pool.closed:
                self._pool.close()
            self._pool = None
            self._schema_ready = False


_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


class RedisEnvLock:
    """Distributed per-environment lock using Redis SET NX PX and Lua release."""

    def __init__(self, redis_url: str) -> None:
        self.redis_url = redis_url
        self._client: redis.Redis[Any] = redis.Redis.from_url(redis_url, decode_responses=True)

    def acquire(self, env_id: str, *, ttl_ms: int = 30000, token: str | None = None) -> str | None:
        """Acquire lock:env:{env_id}; return lock token on success or None if held."""
        lock_token = token or uuid.uuid4().hex
        acquired = self._client.set(f"lock:env:{env_id}", lock_token, nx=True, px=ttl_ms)
        return lock_token if acquired else None

    def release(self, env_id: str, token: str) -> bool:
        """Release lock:env:{env_id} only if the stored token matches."""
        released = self._client.eval(_RELEASE_LOCK_LUA, 1, f"lock:env:{env_id}", token)
        return bool(released)


class LangfuseTelemetryAdapter:
    """TelemetryPort adapter backed by Langfuse with automatic no-op fallback."""

    def __init__(
        self,
        *,
        public_key: str = "",
        secret_key: str = "",
        host: str = "",
    ) -> None:
        self._client: Langfuse | None
        if public_key and secret_key:
            kwargs: dict[str, Any] = {
                "public_key": public_key,
                "secret_key": secret_key,
            }
            if host:
                kwargs["host"] = host
            self._client = Langfuse(**kwargs)
        else:
            self._client = None

    @property
    def enabled(self) -> bool:
        """Return True when a live Langfuse client is configured."""
        return self._client is not None

    def emit(self, event_type: str, payload: dict[str, object]) -> None:
        """Emit a structured telemetry event to Langfuse (no-op when disabled)."""
        if self._client is None:
            return
        try:
            self._client.create_event(name=event_type, metadata=dict(payload))
        except Exception:
            logger.debug("Langfuse emit failed", exc_info=True)

    def record_score(self, trace_id: str, name: str, value: float) -> None:
        """Record a numeric evaluation score for a Langfuse trace (no-op when disabled)."""
        if self._client is None:
            return
        try:
            self._client.create_score(trace_id=trace_id, name=name, value=value)
        except Exception:
            logger.debug("Langfuse record_score failed", exc_info=True)

    def flush(self) -> None:
        """Flush buffered events to Langfuse if enabled."""
        if self._client is not None:
            try:
                self._client.flush()
            except Exception:
                logger.debug("Langfuse flush failed", exc_info=True)
