"""The per-invocation context, the closed result set, and the handler type."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class CallContext:
    """What every handler knows about this one invocation."""

    trace: str
    feature: str = ""
    channel: str = ""
    deadline_ms: int | None = None
    locale: str = "en"


Handler = Callable[[CallContext, Any], Any]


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
