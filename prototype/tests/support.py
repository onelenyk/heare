"""Small helpers shared by the prototype contract tests."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from kernel.adapters import AllowAll, FakeClock, MemoryBackend
from kernel.core import Kernel

ROOT = Path(__file__).resolve().parents[1]
KINDS = ROOT / "kinds"
FEATURES = ROOT / "features"


async def settle(turns: int = 60) -> None:
    for _ in range(turns):
        await asyncio.sleep(0)


def local_epoch(year: int, month: int, day: int, hour: int, minute: int = 0) -> float:
    return time.mktime((year, month, day, hour, minute, 0, 0, 0, -1))


def write_feature(root: Path, name: str, *, needs: tuple[str, ...] = ("events",),
                  source: str) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    needs_line = "[" + ", ".join(f'"{need}"' for need in needs) + "]"
    (folder / "feature.toml").write_text(
        f'name = "{name}"\nabout = "{name}"\nversion = 1\nmode = "inline"\nneeds = {needs_line}\n',
        encoding="utf-8",
    )
    (folder / "feature.py").write_text(source, encoding="utf-8")
    return folder


async def boot(features_dir: Path = FEATURES, *, clock: FakeClock | None = None,
               backend: MemoryBackend | None = None, approver=None) -> Kernel:
    kernel = Kernel(
        clock=clock or FakeClock(local_epoch(2026, 12, 19, 8, 0)),
        backend=backend or MemoryBackend(),
        approver=approver if approver is not None else AllowAll(),
    )
    await kernel.boot(kinds_dir=KINDS, features_dir=features_dir)
    return kernel
