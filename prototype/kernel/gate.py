"""The permission gate: default deny, decided by the capability's effect."""

from __future__ import annotations

import logging
from typing import Any

from .adapters import Approver
from .context import ApprovalRequest, CallContext

logger = logging.getLogger("kernel.gate")
EFFECTS = ("local", "change", "exec")
ASKED = frozenset({"change", "exec"})


class Gate:
    def __init__(self, approver: Approver) -> None:
        self._approver = approver
        self.asked = 0

    @staticmethod
    def required(effect: str) -> bool:
        return effect in ASKED

    async def allow(self, capability: str, owner: str, effect: str, args: Any,
                    ctx: CallContext) -> bool:
        self.asked += 1
        request = ApprovalRequest(capability, owner, effect, args, ctx)
        try:
            return bool(await self._approver.allow(request))
        except Exception:
            logger.exception("approver failed for %s", capability)
            return False
