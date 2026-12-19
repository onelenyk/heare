"""A tiny walk through the prototype: boot → call → restart → timer → gate.

Run:  uv run python prototype/demo.py
"""

from __future__ import annotations

import asyncio
import pathlib
import tempfile
import time

from kernel.adapters import FakeClock, MemoryBackend, ScriptedApprover
from kernel.context import CallContext
from kernel.core import Kernel

ROOT = pathlib.Path(__file__).resolve().parent
KINDS = ROOT / "kinds"
FEATURES = ROOT / "features"


def local(hour: int, minute: int = 0) -> float:
    return time.mktime((2026, 12, 19, hour, minute, 0, 0, 0, -1))


async def settle(turns: int = 60) -> None:
    for _ in range(turns):
        await asyncio.sleep(0)


async def main() -> None:
    backend = MemoryBackend()
    kernel = Kernel(clock=FakeClock(local(8)), backend=backend, approver=ScriptedApprover(True))
    catalog: list[dict] = []
    panels: list[dict] = []
    kernel.bus.on("demo", "model.tool", lambda ctx, data: catalog.append(data))
    kernel.bus.on("demo", "page.panel", lambda ctx, data: panels.append(data))

    print("── 1. boot ────────────────────────────────────────────────")
    await kernel.boot(kinds_dir=KINDS, features_dir=FEATURES)
    await settle()
    print("фічі:", ", ".join(kernel.features))
    print("інструменти для моделі:")
    for item in sorted(catalog, key=lambda c: c["name"]):
        print(f"  • {item['name']:<20} {item['description']}")
    print("панелі для сторінки:")
    for panel in panels:
        print(f"  • {panel['id']:<12} «{panel['title']}»")
    print("capabilities у ядрі:", ", ".join(kernel.caps.names()))

    print("\n── 2. голос: «нагадай о 9:00 випити воду» ────────────────")
    ctx = CallContext(trace=kernel.new_trace(), channel="voice")
    result = await kernel.bus.call(
        "reminders.remind", {"text": "випити воду", "when": "09:00"}, ctx=ctx
    )
    print(f"call reminders.remind (trace={ctx.trace}) → {result}")
    for row in kernel.timers.pending():
        print(f"  таймер на диску: {time.strftime('%H:%M', time.localtime(row['due']))} → {row['topic']} (trace={row['trace']})")

    print("\n── 3. перезапуск о 08:30 (той самий диск) ────────────────")
    await kernel.stop()
    clock = FakeClock(local(8, 30))
    kernel = Kernel(clock=clock, backend=backend, approver=ScriptedApprover(True))
    said: list[tuple[str, str]] = []
    kernel.bus.on("voice-demo", "say.voice", lambda c, d: said.append((d["text"], c.trace)))
    await kernel.boot(kinds_dir=KINDS, features_dir=FEATURES)
    await settle()
    print("після рестарту таймер усе ще в розкладі:", len(kernel.timers.pending()))
    clock.advance_to(local(9, 1))
    await settle()
    print("о 09:00 канал voice отримав:", said)
    print("таймерів лишилось:", len(kernel.timers.pending()))
    await kernel.stop()

    print("\n── 4. гейт: зміна світу без дозволу ──────────────────────")
    with tempfile.TemporaryDirectory() as tmp:
        folder = pathlib.Path(tmp) / "world"
        folder.mkdir()
        (folder / "feature.toml").write_text(
            'name = "world"\nabout = "demo"\nversion = 1\nneeds = []\n', encoding="utf-8"
        )
        (folder / "feature.py").write_text(
            'async def setup(k):\n'
            '    async def open_door(call, args):\n'
            '        return "двері відчинено"\n'
            '    return {"tools": [{"name": "open_door", "about": "Open a door",\n'
            '                       "params": {}, "effect": "change", "run": open_door}]}\n',
            encoding="utf-8",
        )
        for answer in (False, True):
            approver = ScriptedApprover(answer)
            probe = Kernel(clock=FakeClock(local(8)), backend=MemoryBackend(), approver=approver)
            await probe.boot(kinds_dir=KINDS, features_dir=pathlib.Path(tmp))
            res = await probe.bus.call("world.open_door", {}, ctx=CallContext(trace="gate"))
            verdict = "так" if answer else "ні"
            print(f"людина сказала «{verdict}» → {res}")
            await probe.stop()


if __name__ == "__main__":
    asyncio.run(main())
