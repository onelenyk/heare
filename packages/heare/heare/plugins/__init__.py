"""A small kernel for isolated features: one bus, one expose door.

A feature is a folder under ``features/<name>/`` whose ``feature.py`` exposes
``NAME``, ``ABOUT``, ``NEEDS`` and ``setup(k)``.  ``setup`` returns a plain
dict of sections (``tools``, ``panel``, ``on``, ...) that the kernel turns
into catalog entries and exposed capabilities.  The kernel knows no feature
and no section by name; the sections live in ``kinds.py``.

See ``prototype/PLAN.md`` for the stages and the contract.
"""

from __future__ import annotations

from heare.plugins.channels import Channel, Channels
from heare.plugins.context import (
    ApprovalRequest,
    CallContext,
    CallResult,
    Failed,
    Failure,
    Handler,
    Ok,
)
from heare.plugins.kernel import Kernel
from heare.plugins.scope import Capability, FeatureApi, FeatureState, KindContext, Store

__all__ = [
    "ApprovalRequest",
    "CallContext",
    "CallResult",
    "Capability",
    "Channel",
    "Channels",
    "Failed",
    "Failure",
    "FeatureApi",
    "FeatureState",
    "Handler",
    "KindContext",
    "Kernel",
    "Ok",
    "Store",
]
