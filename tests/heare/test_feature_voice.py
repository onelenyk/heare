"""The voice feature declares the microphone and speaker channel."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any

from heare.plugins import Kernel
from heare.plugins.adapters import MemoryBackend

VOICE = (Path(__file__).resolve().parents[2] / "packages" / "heare"
         / "heare" / "features" / "voice")

EXPECTED_CONTROLS = [
    {"name": "mic", "kind": "toggle", "label": "Microphone", "value": False},
    {"name": "speaker", "kind": "toggle", "label": "Sound", "value": True},
    {"name": "volume", "kind": "slider", "label": "Volume", "value": 1.0,
     "min": 0, "max": 1, "step": 0.05},
    {"name": "listen", "kind": "choice", "label": "Answers", "value": "judge",
     "options": [{"value": "judge", "label": "decides itself"},
                 {"value": "name", "label": "only to its name"}]},
    {"name": "keep_heard", "kind": "toggle", "label": "Keep recordings",
     "value": True},
    {"name": "mode", "kind": "label", "label": "State", "value": "paused",
     "head": True},
]


async def boot(tmp_path: Path) -> tuple[Kernel, list[dict[str, Any]]]:
    root = tmp_path / "features"
    root.mkdir()
    shutil.copytree(VOICE, root / "voice",
                    ignore=shutil.ignore_patterns("__pycache__"))
    declared: list[dict[str, Any]] = []
    kernel = Kernel(backend=MemoryBackend())
    kernel.on("channel.declared", lambda ctx, data: declared.append(data))
    await kernel.boot(features_dir=root)
    for _ in range(16):
        await asyncio.sleep(0)
    return kernel, declared


async def test_voice_declares_its_channel(tmp_path):
    kernel, declared = await boot(tmp_path)
    try:
        voice = [entry for entry in declared
                 if isinstance(entry, dict) and entry.get("name") == "voice"]
        assert len(voice) == 1, f"channel.declared never carried voice: {declared!r}"
        channel = voice[0]
        assert channel["feature"] == "voice"
        assert channel["forms"] == ["input", "output"]
        assert channel["about"] == "The microphone and speaker voice channel."
        assert channel["controls"] == EXPECTED_CONTROLS
    finally:
        await kernel.stop()
