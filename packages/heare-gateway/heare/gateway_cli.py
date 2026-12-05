"""CLI entrypoint for ``heare-gateway`` (Telegram and future messaging channels)."""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path
from typing import Any

import httpx

from heare import keys, layout, logs, part
from heare.config import Settings, machine_host
from heare.core.i18n import N_
from heare.gateway.base import BrainBridge
from heare.gateway.telegram import TelegramAdapter, TelegramConfig

logger = logging.getLogger("heare.gateway")

UI = [
    {"name": "enabled", "kind": "toggle", "label": N_("Deliver"), "value": True},
]


def _parse_allow_from(raw: Any) -> tuple[int, ...]:
    if isinstance(raw, (list, tuple, set)):
        items = raw
    elif isinstance(raw, str):
        items = [p.strip() for p in raw.split(",") if p.strip()]
    elif isinstance(raw, int):
        items = [raw]
    else:
        return ()
    out: list[int] = []
    for item in items:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return tuple(out)


def _build_transcriber() -> Any:
    groq_key = str(keys.get("GROQ_API_KEY") or "").strip()
    openai_key = str(keys.get("OPENAI_API_KEY") or "").strip()
    if groq_key:
        url = "https://api.groq.com/openai/v1/audio/transcriptions"
        key, model = groq_key, "whisper-large-v3-turbo"
    elif openai_key:
        url = "https://api.openai.com/v1/audio/transcriptions"
        key, model = openai_key, "whisper-1"
    else:
        return None

    async def _transcribe(audio_bytes: bytes, ext: str) -> str:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {key}"},
                data={"model": model},
                files={"file": (f"voice.{ext}", audio_bytes, f"audio/{ext}")},
            )
            resp.raise_for_status()
            data = resp.json()
            return str(data.get("text") or "").strip()

    return _transcribe


async def run(*, brain_url: str | None = None) -> int:
    if brain_url is not None:
        is_local = "127.0.0.1" in brain_url or "localhost" in brain_url
        settings = (
            Settings(url=brain_url, machine_token_file="/nonexistent/machine_token")
            if is_local
            else Settings(url=brain_url)
        )
    else:
        settings = Settings()
    if settings.telegram_enabled is False:
        logger.info("telegram_enabled is false in config; exiting.")
        return 0
    token = str(keys.get("TELEGRAM_BOT_TOKEN") or settings.telegram_bot_token or "").strip()
    if not token:
        logger.error("TELEGRAM_BOT_TOKEN is not set (add it via keys or environment).")
        return 1

    allow_from = _parse_allow_from(settings.telegram_allow_from)
    raw_chat = settings.telegram_chat_id
    default_chat_id = int(raw_chat) if str(raw_chat).strip().lstrip("-").isdigit() else None
    state_path = Path(settings.parts_dir).parent / "telegram_state.json"

    adapter = TelegramAdapter(
        TelegramConfig(
            token=token,
            allow_from=allow_from,
            default_chat_id=default_chat_id,
            state_path=state_path,
        ),
        transcribe=_build_transcriber(),
        allow_from_fn=lambda: _parse_allow_from(settings.telegram_allow_from),
    )
    bridge = BrainBridge(adapter)
    host = machine_host()

    async def work(wire: part.Wire) -> None:
        bridge.attach(wire)
        wire.report({"enabled": bridge.enabled})
        try:
            await adapter.poll_forever(bridge)
        finally:
            await bridge.settle()
            await adapter.aclose()

    return await part.live(
        {
            "channel": "telegram",
            "forms": ["input", "output"],
            "about": "a Telegram gateway",
            "key": f"telegram@{host}",
            "host": host,
            "ui": UI,
            "hears": "all",
        },
        work,
        on_event=bridge.on_event,
        settings=settings,
    )


def main() -> int:
    parser = argparse.ArgumentParser(prog="heare-gateway")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--allow", type=int, help="Allow a Telegram user/chat ID in config.toml and exit.")
    parser.add_argument("--brain", help="Override brain URL (e.g. http://127.0.0.1:9790).")
    args = parser.parse_args()
    logs.setup(args.verbose)
    layout.settle()
    if args.allow is not None:
        settings = Settings()
        current = list(_parse_allow_from(settings.telegram_allow_from))
        if args.allow not in current:
            current.append(args.allow)
        settings.set("telegram_allow_from", ",".join(str(x) for x in current))
        return 0
    try:
        return asyncio.run(run(brain_url=args.brain))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
