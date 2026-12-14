"""What the tools need from the world without naming the part that owns it."""

from __future__ import annotations

from typing import Protocol


class Bodies(Protocol):
    """The parts as the registry knows them, and a way to ask one.

    The door owns the registry; the voice reads it through this, the same
    truth the hands read over HTTP."""

    def skilled(self) -> dict[str, dict]: ...

    def parts(self) -> dict[str, dict]: ...

    async def call(self, pid: str, name: str, args: dict) -> dict: ...
