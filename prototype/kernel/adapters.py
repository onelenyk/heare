"""Clock, storage, ids and approval adapters: the real ones and the test ones."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Protocol

from .context import ApprovalRequest


class Clock(Protocol):
    def now(self) -> float: ...
    async def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def now(self) -> float:
        return time.time()

    async def sleep(self, seconds: float) -> None:
        if seconds > 0:
            await asyncio.sleep(seconds)


class FakeClock:
    """Virtual time: sleep returns only once advance_to() passes its deadline."""

    def __init__(self, start: float) -> None:
        self._now = float(start)
        self._waiters: list[tuple[float, asyncio.Future[None]]] = []

    def now(self) -> float:
        return self._now

    async def sleep(self, seconds: float) -> None:
        if seconds <= 0:
            await asyncio.sleep(0)
            return
        future = asyncio.get_running_loop().create_future()
        self._waiters.append((self._now + seconds, future))
        await future

    def advance_to(self, when: float) -> None:
        self._now = max(self._now, float(when))
        rest: list[tuple[float, asyncio.Future[None]]] = []
        for deadline, future in self._waiters:
            if deadline <= self._now:
                if not future.done():
                    future.set_result(None)
            else:
                rest.append((deadline, future))
        self._waiters = rest


class StoreBackend(Protocol):
    def load(self, key: str) -> dict: ...
    def save(self, key: str, data: dict) -> None: ...


class MemoryBackend:
    def __init__(self) -> None:
        self._data: dict[str, dict] = {}

    def load(self, key: str) -> dict:
        return copy.deepcopy(self._data.get(key, {}))

    def save(self, key: str, data: dict) -> None:
        self._data[key] = copy.deepcopy(data)


class FsBackend:
    """One JSON file per key, written atomically (temp file + rename)."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_." else "__" for c in key)
        return self._root / f"{safe}.json"

    def load(self, key: str) -> dict:
        path = self._path(key)
        if not path.exists():
            return {}
        with path.open(encoding="utf-8") as handle:
            return json.load(handle)

    def save(self, key: str, data: dict) -> None:
        path = self._path(key)
        fd, tmp = tempfile.mkstemp(dir=self._root, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


class Approver(Protocol):
    async def allow(self, request: ApprovalRequest) -> bool: ...


class DenyAll:
    async def allow(self, request: ApprovalRequest) -> bool:
        return False


class AllowAll:
    async def allow(self, request: ApprovalRequest) -> bool:
        return True


class ScriptedApprover:
    """Answers in order; an exhausted script denies."""

    def __init__(self, *answers: bool) -> None:
        self._answers = list(answers)
        self.requests: list[ApprovalRequest] = []

    async def allow(self, request: ApprovalRequest) -> bool:
        self.requests.append(request)
        return self._answers.pop(0) if self._answers else False


class Ids:
    def __init__(self, prefix: str = "id") -> None:
        self._prefix = prefix
        self._n = 0

    def next(self) -> str:
        self._n += 1
        return f"{self._prefix}-{self._n}"
