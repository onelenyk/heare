"""Structured JSON logging and Prometheus metrics for the Sasori runtime."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

BRAIN_TICKS_TOTAL = Counter(
    "sasori_brain_ticks_total",
    "Total Sasori brain ticks",
    ["channel", "mode", "ok"],
)
BRAIN_TICK_SECONDS = Histogram(
    "sasori_brain_tick_duration_seconds",
    "Duration of brain ticks",
    ["channel"],
)
LLM_FALLBACKS_TOTAL = Counter(
    "sasori_llm_fallbacks_total",
    "Total LLM fallbacks",
    ["reason"],
)
ACTIVE_BRAIN_SESSIONS = Gauge(
    "sasori_active_brain_sessions",
    "Active brain sessions",
)


class JsonLogFormatter(logging.Formatter):
    """Format log records as single-line JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        trace_id = getattr(record, "trace_id", None)
        if trace_id is not None:
            payload["trace_id"] = trace_id
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_json_logging(level: str = "INFO") -> None:
    """Attach a JsonLogFormatter stream handler to the 'sasori' logger once."""
    logger = logging.getLogger("sasori")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not any(isinstance(h.formatter, JsonLogFormatter) for h in logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        logger.addHandler(handler)
    logger.propagate = False


def record_tick_metric(channel: str, mode: str, ok: bool, duration_s: float) -> None:
    """Record brain tick count and duration metrics."""
    BRAIN_TICKS_TOTAL.labels(channel=channel, mode=mode, ok=str(ok).lower()).inc()
    BRAIN_TICK_SECONDS.labels(channel=channel).observe(duration_s)


def metrics_payload() -> tuple[bytes, str]:
    """Return encoded Prometheus metrics and content type header."""
    return generate_latest(), CONTENT_TYPE_LATEST
