"""Mind, features, intents, backups, updates, and screens routes for ``heare.api``."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import signal
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aiohttp import web

from heare.api import backup
from heare.api.update import UpdateError, Updates
from heare.core.conversation import Core

logger = logging.getLogger("heare.api")

_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,60}")
BRAIN_MACHINE = "machine@brain"
BACKUP_LIMIT = 2 * 1024**3
UPDATE_FIRST_S = 60.0
UPDATE_EVERY_S = 24 * 3600.0
SCREEN_CSP = (
    "sandbox allow-scripts; default-src 'none'; "
    "script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:"
)


def register_mind_routes(
    app: web.Application,
    *,
    core: Core,
    settings: Any,
    mind: Any,
    features: Any,
    engine: Any,
    updates: Updates,
    home: Path,
    screens: Path,
    build_info: dict[str, Any],
    read_body: Callable[[web.Request], Awaitable[dict]],
    handed: Callable[[str], web.Response],
) -> None:
    """Attach mind, memory, features, intents, backups, update, and screen routes."""

    async def memory(request: web.Request) -> web.Response:
        query = request.query.get("q", "").strip()
        if core.memory is None or not query:
            raise web.HTTPBadRequest(text="nothing to look for")
        found = await core.memory.recall(query, request.query.get("when", ""))
        return web.json_response({"said": found})

    async def list_features(request: web.Request) -> web.Response:
        if features is None:
            return web.json_response({"groups": [], "features": []})
        return web.json_response(await asyncio.to_thread(features.list))

    async def act_feature(request: web.Request) -> web.Response:
        if features is None or not features.has(request.match_info["id"]):
            raise web.HTTPNotFound(text="no such feature")
        data = await read_body(request)
        try:
            answer = await features.act(
                request.match_info["id"], data.get("name"), data.get("value")
            )
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from None
        return web.json_response(answer)

    def hand() -> Any:
        if mind is None:
            raise web.HTTPServiceUnavailable(text="memory is not open here")
        return mind

    async def mind_snapshot(request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(hand().snapshot))

    async def sources_list(request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(hand().sources))

    async def source_import(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        known = await asyncio.to_thread(hand().sources)
        if not any(s["name"] == name and s["found"] for s in known):
            raise web.HTTPNotFound(text="no such source")
        if hand().importing(name):
            raise web.HTTPConflict(text="already reading it")
        kinds = (await read_body(request)).get("kinds")

        def told(done: int, total: int) -> None:
            core.state.emit("sources", name=name, done=done, total=total)

        def ended(report: Any) -> None:
            core.state.emit(
                "sources",
                name=name,
                finished=True,
                added=report.added,
                read=report.read,
                error=report.error,
            )
            core.state.emit("mind", what="fact", action="imported")

        hand().start_import(
            name, set(kinds) if isinstance(kinds, list) else None, core.model, told, ended
        )
        told(0, 0)
        return web.json_response({"started": True}, status=202)

    async def source_undo(request: web.Request) -> web.Response:
        gone = await asyncio.to_thread(hand().undo_source, request.match_info["name"])
        core.state.emit("mind", what="fact", action="undone")
        return web.json_response({"gone": gone})

    async def confirm_fact(request: web.Request) -> web.Response:
        fact_id = int(request.match_info["id"])
        if not await asyncio.to_thread(hand().confirm, fact_id):
            raise web.HTTPNotFound(text="no such fact")
        core.state.emit("mind", what="fact", action="confirmed", id=fact_id)
        return web.json_response({"ok": True})

    async def reject_fact(request: web.Request) -> web.Response:
        fact_id = int(request.match_info["id"])
        if not await asyncio.to_thread(hand().reject, fact_id):
            raise web.HTTPNotFound(text="no such fact")
        core.state.emit("mind", what="fact", action="rejected", id=fact_id)
        return web.json_response({"ok": True})

    async def cancel_reminder(request: web.Request) -> web.Response:
        intent_id = int(request.match_info["id"])
        if not await asyncio.to_thread(hand().cancel, intent_id):
            raise web.HTTPNotFound(text="no such reminder")
        core.state.emit("mind", what="reminder", action="cancelled", id=intent_id)
        return web.json_response({"ok": True})

    async def intents_held(request: web.Request) -> web.Response:
        if engine is None:
            return web.json_response({"intents": []})
        return web.json_response(
            {
                "intents": [
                    {
                        "id": intent.id,
                        "what": intent.what,
                        "why": intent.why,
                        "weight": intent.weight,
                        "made": intent.made,
                        "not_before": intent.not_before,
                    }
                    for intent in engine.held()
                ]
            }
        )

    async def intent_say(request: web.Request) -> web.Response:
        intent_id = int(request.match_info["id"])
        if engine is None or not engine.say_now(intent_id):
            raise web.HTTPNotFound(text="no such intent")
        return web.json_response({"ok": True})

    async def intent_drop(request: web.Request) -> web.Response:
        intent_id = int(request.match_info["id"])
        if engine is None or not engine.drop(intent_id):
            raise web.HTTPNotFound(text="no such intent")
        return web.json_response({"ok": True})

    async def save_profile(request: web.Request) -> web.Response:
        data = await read_body(request)
        try:
            await asyncio.to_thread(hand().save_profile, data.get("key"), data.get("text"))
        except ValueError as why:
            raise web.HTTPBadRequest(text=str(why)) from None
        core.state.emit("mind", what="profile", action="saved", id=data.get("key"))
        return web.json_response({"ok": True})

    async def mind_journal(request: web.Request) -> web.Response:
        raw = request.query.get("limit", "50")
        try:
            limit = int(raw)
        except ValueError:
            raise web.HTTPBadRequest(text="limit must be an integer") from None
        limit = min(100, max(1, limit))
        try:
            answer = await asyncio.to_thread(hand().journal, limit)
        except RuntimeError as exc:
            raise web.HTTPServiceUnavailable(text=str(exc)) from None
        return web.json_response(answer)

    async def mind_search(request: web.Request) -> web.Response:
        query = request.query.get("q", "").strip()
        if not query:
            raise web.HTTPBadRequest(text="nothing to look for")
        if len(query) > 500:
            raise web.HTTPBadRequest(text="query is too long")
        try:
            answer = await hand().search(query, request.query.get("when", ""))
        except RuntimeError as exc:
            raise web.HTTPServiceUnavailable(text=str(exc)) from None
        return web.json_response(answer)

    async def backups_list(request: web.Request) -> web.Response:
        listed = await asyncio.to_thread(backup.listing, home)
        return web.json_response(
            {
                "backups": listed,
                "restored": backup.restored(home),
                "folder": str(home / "backups"),
                "external": str(settings.backup_external_dir or ""),
            }
        )

    async def backups_make(request: web.Request) -> web.Response:
        data = await read_body(request)
        made = await asyncio.to_thread(
            backup.make,
            home,
            sound=data.get("sound") is not False,
            version=build_info["version"],
        )
        listed = await asyncio.to_thread(backup.listing, home)
        entry = next(b for b in listed if b["name"] == made.name)
        outside = str(settings.backup_external_dir or "")
        if outside:
            try:
                entry["external"] = await asyncio.to_thread(
                    backup.send, made, outside, home=home)
            except backup.BackupError as exc:
                entry["external_error"] = str(exc)
        return web.json_response(entry)

    async def backups_get(request: web.Request) -> web.StreamResponse:
        path = home / "backups" / request.match_info["name"]
        if not path.is_file():
            raise web.HTTPNotFound(text="no such backup")
        return web.FileResponse(
            path,
            headers={
                "Content-Type": "application/zip",
                "Content-Disposition": f'attachment; filename="{path.name}"',
            },
        )

    async def backups_bring(request: web.Request) -> web.Response:
        folder = home / "backups"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        partial = folder / f".brought-{secrets.token_hex(4)}.zip"
        size = 0
        try:
            with partial.open("wb") as out:
                async for chunk in request.content.iter_chunked(1 << 20):
                    size += len(chunk)
                    if size > BACKUP_LIMIT:
                        raise web.HTTPRequestEntityTooLarge(
                            max_size=BACKUP_LIMIT, actual_size=size
                        )
                    out.write(chunk)
            try:
                await asyncio.to_thread(backup.check, partial)
            except backup.BackupError as exc:
                raise web.HTTPBadRequest(text=str(exc)) from None
            partial.chmod(0o600)
            target = backup.free_name(folder)
            os.replace(partial, target)
        finally:
            partial.unlink(missing_ok=True)
        listed = await asyncio.to_thread(backup.listing, home)
        return web.json_response(next(b for b in listed if b["name"] == target.name))

    async def backups_restore(request: web.Request) -> web.Response:
        path = home / "backups" / request.match_info["name"]
        if not path.is_file():
            raise web.HTTPNotFound(text="no such backup")
        try:
            manifest = await asyncio.to_thread(backup.stage, home, path)
        except backup.BackupError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from None
        logger.warning("restoring from %s: the brain exits to take its place", path.name)
        asyncio.get_running_loop().call_later(0.5, os.kill, os.getpid(), signal.SIGTERM)
        return web.json_response({"ok": True, "made": manifest.get("made")})

    async def update_get(request: web.Request) -> web.Response:
        return web.json_response(updates.state)

    async def update_check(request: web.Request) -> web.Response:
        return web.json_response(await updates.check())

    async def update_install(request: web.Request) -> web.Response:
        try:
            return web.json_response(await updates.install())
        except UpdateError as exc:
            raise web.HTTPConflict(text=str(exc)) from None

    async def update_failed(request: web.Request) -> web.Response:
        data = await read_body(request)
        return web.json_response(updates.failed(str(data.get("why") or "")))

    async def update_machine(request: web.Request) -> web.Response:
        data = await read_body(request)
        machine = str(data.get("machine") or "")
        if not machine.startswith("machine@"):
            raise web.HTTPBadRequest(text="machine is a machine@ pid")
        try:
            return web.json_response(updates.ask_machine(machine))
        except UpdateError as exc:
            raise web.HTTPConflict(text=str(exc)) from None

    async def update_mine(request: web.Request) -> web.Response:
        return web.json_response(
            updates.for_machine(
                request.get("part") or BRAIN_MACHINE,
                str(request.query.get("version") or ""),
                re.sub(r"[^a-z0-9_]", "", str(request.query.get("arch") or ""))[:16],
            )
        )

    async def update_mine_failed(request: web.Request) -> web.Response:
        data = await read_body(request)
        return web.json_response(
            updates.machine_failed(
                request.get("part") or BRAIN_MACHINE, str(data.get("why") or "")
            )
        )

    async def update_mine_progress(request: web.Request) -> web.Response:
        data = await read_body(request)
        return web.json_response(
            updates.progress(
                request.get("part") or BRAIN_MACHINE,
                data.get("received"),
                data.get("total"),
            )
        )

    async def asking_for_updates(_app: web.Application):
        async def every_day() -> None:
            await asyncio.sleep(UPDATE_FIRST_S)
            while True:
                if settings.update_check is not False:
                    try:
                        await updates.check()
                    except Exception:  # noqa: BLE001
                        logger.exception("could not ask about a new version")
                await asyncio.sleep(UPDATE_EVERY_S)

        task = asyncio.create_task(every_day())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def mind_forget(request: web.Request) -> web.Response:
        data = await read_body(request)
        try:
            forgotten = await hand().forget(data.get("ids"))
        except ValueError as why:
            raise web.HTTPBadRequest(text=str(why)) from None
        except RuntimeError as exc:
            raise web.HTTPServiceUnavailable(text=str(exc)) from None
        core.state.emit("mind", what="journal", action="forgotten", count=len(data["ids"]))
        return web.json_response({"ok": True, "forgotten": forgotten})

    def screen_path(request: web.Request) -> Path:
        name = request.match_info["name"]
        if not _NAME.fullmatch(name):
            raise web.HTTPBadRequest(text="a screen's name is lowercase letters and digits")
        return screens / f"{name}.html"

    async def list_screens(request: web.Request) -> web.Response:
        found = sorted(p.stem for p in screens.glob("*.html")) if screens.is_dir() else []
        return web.json_response(found)

    async def save_screen(request: web.Request) -> web.Response:
        path = screen_path(request)
        html = str((await read_body(request)).get("html", ""))
        if not html.strip():
            raise web.HTTPBadRequest(text="an empty screen")
        screens.mkdir(parents=True, exist_ok=True)
        path.write_text(html, encoding="utf-8")
        core.state.emit("screen", name=path.stem)
        return web.json_response({"saved": path.stem})

    async def show_screen(request: web.Request) -> web.Response:
        path = screen_path(request)
        if not path.is_file():
            raise web.HTTPNotFound(text="no such screen")
        shown = handed(path.read_text(encoding="utf-8"))
        shown.headers["Content-Security-Policy"] = SCREEN_CSP
        return shown

    app.cleanup_ctx.append(asking_for_updates)
    app.add_routes(
        [
            web.get("/api/memory", memory),
            web.get("/api/features", list_features),
            web.post("/api/features/{id:[a-z][a-z0-9_-]*}/act", act_feature),
            web.get("/api/mind", mind_snapshot),
            web.get("/api/mind/journal", mind_journal),
            web.get("/api/mind/search", mind_search),
            web.post("/api/mind/journal/forget", mind_forget),
            web.get("/api/update", update_get),
            web.post("/api/update/check", update_check),
            web.post("/api/update/install", update_install),
            web.post("/api/update/failed", update_failed),
            web.post("/api/update/machine", update_machine),
            web.get("/api/update/mine", update_mine),
            web.post("/api/update/mine/failed", update_mine_failed),
            web.post("/api/update/mine/progress", update_mine_progress),
            web.get("/api/backups", backups_list),
            web.post("/api/backups", backups_make),
            web.post("/api/backups/bring", backups_bring),
            web.get(f"/api/backups/{{name:{backup.NAME}}}", backups_get),
            web.post(f"/api/backups/{{name:{backup.NAME}}}/restore", backups_restore),
            web.post("/api/mind/facts/{id:\\d+}/confirm", confirm_fact),
            web.get("/api/mind/sources", sources_list),
            web.post("/api/mind/sources/{name}/import", source_import),
            web.post("/api/mind/sources/{name}/undo", source_undo),
            web.post("/api/mind/facts/{id:\\d+}/reject", reject_fact),
            web.post("/api/mind/reminders/{id:\\d+}/cancel", cancel_reminder),
            web.get("/api/intents", intents_held),
            web.post("/api/intents/{id:\\d+}/now", intent_say),
            web.post("/api/intents/{id:\\d+}/drop", intent_drop),
            web.put("/api/mind/profile", save_profile),
            web.get("/api/screens", list_screens),
            web.put("/api/screens/{name}", save_screen),
            web.get("/screens/{name}", show_screen),
        ]
    )
