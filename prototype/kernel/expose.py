"""Capabilities exposed outside a feature: the only way in, with the gate."""

from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from .context import CallContext, CallResult, Failed, Failure, Ok

logger = logging.getLogger("kernel.expose")
Handler = Callable[[CallContext, dict], Awaitable[Any] | Any]


@dataclass
class Capability:
    name: str
    owner: str
    effect: str
    timeout: float
    handler: Handler


class Exposed:
    def __init__(self, kernel: Any) -> None:
        self._kernel = kernel
        self._caps: dict[str, Capability] = {}

    def add(self, cap: Capability) -> Capability:
        previous = self._caps.get(cap.name)
        if previous is not None:
            raise ValueError(f"{cap.name!r} already belongs to {previous.owner!r}")
        self._caps[cap.name] = cap
        return cap

    def remove(self, name: str) -> None:
        self._caps.pop(name, None)

    def get(self, name: str) -> Capability | None:
        return self._caps.get(name)

    def names(self) -> list[str]:
        return sorted(self._caps)

    def owners(self) -> dict[str, str]:
        return {name: cap.owner for name, cap in self._caps.items()}

    async def invoke(self, cap: Capability, args: dict, ctx: CallContext) -> CallResult:
        try:
            async with asyncio.timeout(cap.timeout):
                value = cap.handler(ctx, args)
                if inspect.isawaitable(value):
                    value = await value
            return Ok(value)
        except TimeoutError:
            return Failed(Failure.TIMEOUT, f"{cap.name} did not answer in {cap.timeout}s")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._kernel.mark_trouble(cap.owner, exc)
            return Failed(Failure.ERROR, str(exc) or type(exc).__name__)
