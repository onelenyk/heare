"""A small kernel for isolated features: one bus, one expose door.

A feature is a folder under ``features/<name>/`` whose ``feature.py`` exposes
``NAME``, ``ABOUT``, ``NEEDS`` and ``setup(k)``.  ``setup`` returns a plain
dict of sections (``tools``, ``panel``, ``on``, ...) that the kernel turns
into catalog entries and exposed capabilities.  The kernel knows no feature
and no section by name; the sections live in ``kinds.py``.

See ``prototype/PLAN.md`` for the stages and the contract.
"""

from __future__ import annotations

from heare.kernel.channels import Channel, Channels
from heare.kernel.context import (
    ApprovalRequest,
    CallContext,
    CallResult,
    Failed,
    Failure,
    Handler,
    Ok,
)
from heare.kernel.kernel import Kernel
from heare.kernel.scope import Capability, PluginApi, PluginContext, PluginState, Store

__all__ = [
    "ApprovalRequest",
    "CallContext",
    "CallResult",
    "Capability",
    "Channel",
    "Channels",
    "Failed",
    "Failure",
    "Handler",
    "Kernel",
    "Ok",
    "PluginApi",
    "PluginContext",
    "PluginState",
    "Store",
]
