"""Pairing, settings, models, and API key routes for ``heare.api``."""

from __future__ import annotations

import asyncio
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aiohttp import web

from heare import keys
from heare.api import auth, notify
from heare.api import pair as codes
from heare.core.conversation import Core
from heare.providers import PROVIDERS, check_key, list_models


class Slow:
    """Ten tries a minute from one address: the code is short, the door is not."""

    def __init__(self, limit: int = 10) -> None:
        self._limit = limit
        self._seen: dict[str, list[float]] = {}

    def allow(self, who: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        seen = [t for t in self._seen.get(who, []) if now - t < 60.0]
        self._seen[who] = seen
        if len(seen) >= self._limit:
            return False
        seen.append(now)
        return True


class Hourly:
    """A few codes an hour for the whole brain, whoever asks for them.

    The request door is open to any browser that can reach the brain, and a
    Telegram chat is somebody's phone: ten messages an hour is the most a
    stranger with a script can put on it.
    """

    def __init__(self, limit: int = 10) -> None:
        self._limit = limit
        self._taken: list[float] = []

    def allow(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        self._taken = [t for t in self._taken if now - t < 3600.0]
        if len(self._taken) >= self._limit:
            return False
        self._taken.append(now)
        return True


def register_settings_routes(
    app: web.Application,
    *,
    core: Core,
    settings: Any,
    part_tokens: Path,
    session_cookie: str,
    read_body: Callable[[web.Request], Awaitable[dict]],
    check_key_fn: Callable[[str, str], Awaitable[tuple[bool, str]]] = check_key,
    list_models_fn: Callable[[Any, str], Awaitable[list[str]]] = list_models,
    notify_mod: Any = notify,
) -> None:
    """Attach pairing, settings, models, and API key routes."""
    code_path = Path(settings.pair_codes_file)
    pace = Slow()
    asking = Slow(limit=2)
    an_hour = Hourly()
    minted_at: dict[str, float] = {}

    async def pair(request: web.Request) -> web.Response:
        """A machine or a window with a one-time code takes a key of its own."""
        if not pace.allow(request.remote or "?"):
            raise web.HTTPTooManyRequests(text="too many tries")
        data = await read_body(request)
        kind = str(data.get("kind") or "window")
        if kind not in ("machine", "window"):
            raise web.HTTPBadRequest(text="kind is machine or window")
        # The code is asked about, not taken yet: a machine that gave a
        # name already in use must be able to try another with the same code.
        code = str(data.get("code") or "")
        if not codes.alive(code_path, code):
            raise web.HTTPUnauthorized(text="bad code")
        name = re.sub(r"[^A-Za-z0-9._-]", "", str(data.get("name") or ""))[:40]
        if kind == "machine":
            if not name:
                raise web.HTTPBadRequest(text="a machine needs a name")
            # A name is a machine's key. Two machines under one name would
            # take turns replacing each other's key and stopping the other's
            # parts; the person forgets the old card first, or renames this
            # one on its own settings page.
            if auth.known(part_tokens, f"machine@{name}"):
                raise web.HTTPConflict(text="a machine with this name is already connected")
        if not codes.redeem(code_path, code):
            raise web.HTTPUnauthorized(text="bad code")
        who = name or request.remote or "here"
        # Every tab of one browser calls itself "Chrome". A pid of its own per
        # pairing keeps a second tab from revoking the first one's key, which
        # otherwise makes two open tabs take turns asking for a code.
        pid = f"{kind}@{who}" if kind == "machine" else f"window@{who}-{secrets.token_hex(2)}"
        issued_token = auth.issue(part_tokens, pid)
        if kind == "machine":
            return web.json_response({"pid": pid, "token": issued_token})
        answer = web.json_response({"pid": pid})
        secure = (request.scheme == "https"
                  or request.headers.get("X-Forwarded-Proto") == "https")
        answer.set_cookie(session_cookie, issued_token, httponly=True, samesite="Strict",
                          secure=secure, max_age=30 * 24 * 3600, path="/")
        return answer

    async def pair_code(request: web.Request) -> web.Response:
        """A paired page mints a code for a browser that is not paired yet."""
        who = request.remote or "?"
        now = time.time()
        if now - minted_at.get(who, 0.0) < 2.0:
            raise web.HTTPTooManyRequests(text="too fast")
        minted_at[who] = now
        code = codes.make(code_path)
        # The next browser is often not beside the page that minted this: the
        # code also goes to the person's phone. A failed send never refuses
        # the mint — the page still shows it.
        await asyncio.to_thread(notify_mod.carry, code, settings)
        return web.json_response({
            "code": code,
            "ttl": int(codes.TTL_S),
        })

    async def code_request(request: web.Request) -> web.Response:
        """A page that is not paired yet asks the phone for a code.

        The code is never in this answer: it goes to the chat the owner reads,
        so asking for one proves nothing and guessing one gains nothing.
        """
        if not asking.allow(request.remote or "?"):
            raise web.HTTPTooManyRequests(text="too fast")
        if not an_hour.allow():
            raise web.HTTPTooManyRequests(text="too many codes this hour")
        code = codes.make(code_path)
        if not await asyncio.to_thread(notify_mod.carry, code, settings):
            raise web.HTTPConflict(text="telegram is not set up")
        return web.json_response({"sent": True, "ttl": int(codes.TTL_S)})

    async def get_settings(request: web.Request) -> web.Response:
        return web.json_response(settings.view())

    async def set_settings(request: web.Request) -> web.Response:
        try:
            for name, value in (await read_body(request)).items():
                settings.set(name, value)
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from None
        return web.json_response(settings.view())

    async def models(request: web.Request) -> web.Response:
        """The models a provider offers, live when there is a key.

        The live list is a convenience, not a dependency: no key, a bad
        key or a dead endpoint all fall back to the whitelist. The key
        itself never leaves this process.
        """
        name = request.query.get("provider", "").strip().lower()
        config = PROVIDERS.get(name)
        if config is None:
            raise web.HTTPBadRequest(text="unknown provider")
        key = await asyncio.to_thread(keys.get, config.api_key_env)
        source = "whitelist"
        found = list(config.model_whitelist)
        if key:
            try:
                found = await list_models_fn(config, key)
                source = "live"
            except Exception:  # noqa: BLE001 — the whitelist is the fallback
                found = list(config.model_whitelist)
        return web.json_response({
            "provider": config.key,
            "models": found,
            "source": source,
            "default": config.default_model,
        })

    async def get_keys(request: web.Request) -> web.Response:
        """Where each key comes from. Never what it is."""
        return web.json_response(await asyncio.to_thread(keys.view))

    async def set_key(request: web.Request) -> web.Response:
        data = await read_body(request)
        name, value = str(data.get("name", "")), str(data.get("value", "")).strip()
        if name not in keys.NAMES or not value:
            raise web.HTTPBadRequest(text="not a key this assistant uses")
        if not value.isascii() or any(c.isspace() for c in value):
            raise web.HTTPBadRequest(text="this does not look like a key: latin letters and digits only")
        ok, why = await check_key_fn(name, value)
        if not ok:
            raise web.HTTPBadRequest(text=why)
        await asyncio.to_thread(keys.store, name, value)
        core.state.emit("key", name=name)
        return web.json_response({"saved": name, "why": why})

    async def adopt_key(request: web.Request) -> web.Response:
        """Copy a key the environment already holds into the store."""
        name = str((await read_body(request)).get("name", ""))
        if name not in keys.NAMES:
            raise web.HTTPBadRequest(text="not a key this assistant uses")
        if not await asyncio.to_thread(keys.adopt, name):
            raise web.HTTPBadRequest(text="no such key in the environment")
        core.state.emit("key", name=name)
        return web.json_response({"saved": name})

    app.add_routes([
        web.post("/api/pair", pair),
        web.post("/api/pair-code", pair_code),
        web.post("/api/code-request", code_request),
        web.get("/api/settings", get_settings),
        web.post("/api/settings", set_settings),
        web.get("/api/models", models),
        web.get("/api/keys", get_keys),
        web.post("/api/keys", set_key),
        web.post("/api/keys/adopt", adopt_key),
    ])
