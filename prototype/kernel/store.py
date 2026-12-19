"""Per-feature namespaced storage over a backend.

Operations are async so the same feature code works inline and over the
process wire; the backend itself is synchronous.
"""

from __future__ import annotations

import copy
from typing import Any

from .adapters import StoreBackend


class Store:
    def __init__(self, backend: StoreBackend, key: str) -> None:
        self._backend = backend
        self._key = key
        self._data: dict[str, Any] | None = None

    def _load(self) -> dict[str, Any]:
        if self._data is None:
            self._data = self._backend.load(self._key)
        return self._data

    async def put(self, key: str, value: Any) -> None:
        data = self._load()
        data[key] = copy.deepcopy(value)
        self._backend.save(self._key, data)

    async def get(self, key: str, default: Any = None) -> Any:
        return copy.deepcopy(self._load().get(key, default))

    async def all(self) -> dict[str, Any]:
        return copy.deepcopy(self._load())

    async def remove(self, key: str) -> None:
        data = self._load()
        if key in data:
            del data[key]
            self._backend.save(self._key, data)
