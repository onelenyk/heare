"""The per-invocation context and the closed result set."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CallContext:
    """What every handler knows about this one invocation."""

    trace: str
    feature: str = ""
    channel: str = ""
    deadline_ms: int | None = None
    locale: str = "en"


@dataclass(frozen=True)
class ApprovalRequest:
    capability: str
    owner: str
    effect: str
    args: Any
    ctx: CallContext


class Failure:
    DENIED = "denied"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


@dataclass(frozen=True)
class Ok:
    value: Any = None


@dataclass(frozen=True)
class Failed:
    kind: str
    message: str = ""


CallResult = Ok | Failed


def ctx_to_wire(ctx: CallContext) -> dict:
    return {
        "trace": ctx.trace,
        "feature": ctx.feature,
        "channel": ctx.channel,
        "deadline_ms": ctx.deadline_ms,
        "locale": ctx.locale,
    }


def ctx_from_wire(raw: dict | None) -> CallContext:
    raw = raw or {}
    return CallContext(
        trace=str(raw.get("trace") or ""),
        feature=str(raw.get("feature") or ""),
        channel=str(raw.get("channel") or ""),
        deadline_ms=raw.get("deadline_ms"),
        locale=str(raw.get("locale") or "en"),
    )


def encode_result(result: CallResult) -> dict:
    if isinstance(result, Ok):
        return {"ok": True, "value": result.value}
    return {"ok": False, "kind": result.kind, "message": result.message}


def decode_result(raw: object) -> CallResult:
    if not isinstance(raw, dict):
        return Failed(Failure.ERROR, str(raw))
    if raw.get("ok"):
        return Ok(raw.get("value"))
    return Failed(str(raw.get("kind") or Failure.ERROR), str(raw.get("message") or ""))
