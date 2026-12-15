"""Session, message, file upload, and pin routes for ``heare.api``."""

from __future__ import annotations

import mimetypes
from collections.abc import Awaitable, Callable
from urllib.parse import quote

from aiohttp import web

from heare.api.pins import PinStore
from heare.api.sessions import Sessions
from heare.core.conversation import Core
from heare.core.forms import Message


def register_session_routes(
    app: web.Application,
    *,
    core: Core,
    sessions: Sessions,
    pins: PinStore,
    read_body: Callable[[web.Request], Awaitable[dict]],
) -> None:
    """Attach session, message, file, and pin routes."""

    def session_of(request: web.Request) -> str:
        session = request.match_info["id"]
        if not sessions.has(session):
            raise web.HTTPNotFound(text="no such session")
        return session

    def idle() -> None:
        if core.state.phase != "idle":
            raise web.HTTPConflict(text="a turn is under way")

    def went_to(session: str) -> web.Response:
        core.history.clear()
        # A yes belongs to the talk it was given in, not to the next one.
        core.state.grants.clear()
        for task in core.state.tasks.values():
            task.approved.clear()
        if session:
            core.hydrate(sessions.for_model(session))
        if hasattr(core.model, "set_session"):
            core.model.set_session(session or "default")
        core.state.emit("sessions", active=session)
        return web.json_response({"active": session})

    async def sessions_list(request: web.Request) -> web.Response:
        return web.json_response({"active": sessions.active, "items": sessions.listed()})

    async def session_new(request: web.Request) -> web.Response:
        idle()
        return went_to(sessions.new())

    async def session_open(request: web.Request) -> web.Response:
        session = session_of(request)
        idle()
        sessions.open(session)
        return went_to(session)

    async def session_rename(request: web.Request) -> web.Response:
        session = session_of(request)
        sessions.rename(session, str((await read_body(request)).get("title", "")).strip())
        core.state.emit("sessions", active=sessions.active)
        return web.json_response({"ok": True})

    async def session_meta(request: web.Request) -> web.Response:
        session = session_of(request)
        data = await read_body(request)
        sessions.update(
            session,
            pinned=bool(data["pinned"]) if "pinned" in data else None,
            archived=bool(data["archived"]) if "archived" in data else None,
            project=str(data["project"]).strip() if "project" in data else None,
        )
        core.state.emit("sessions", active=sessions.active)
        return web.json_response({"ok": True})

    async def session_delete(request: web.Request) -> web.Response:
        session = session_of(request)
        idle()
        sessions.delete(session)
        pins.drop_session(session)
        if not sessions.active:
            sessions.new()
        return went_to(sessions.active)

    async def session_turns(request: web.Request) -> web.Response:
        return web.json_response(sessions.read(session_of(request)))

    async def pins_list(request: web.Request) -> web.Response:
        return web.json_response({"pins": pins.all(), "active": sessions.active})

    async def pin_add(request: web.Request) -> web.Response:
        data = await read_body(request)
        message = str(data.get("message", ""))
        session = str(data.get("session") or message.rpartition("/")[0])
        try:
            pin = pins.add(
                session,
                message,
                by="person",
                title=str(data.get("title", "")),
                line=str(data.get("line", "")),
                kind=str(data.get("kind", "")),
            )
        except LookupError:
            raise web.HTTPNotFound(text="no such message") from None
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from None
        except OverflowError:
            raise web.HTTPConflict(text="the dock is full") from None
        return web.json_response({"pin": pin})

    async def pin_remove(request: web.Request) -> web.Response:
        if not pins.remove(request.match_info["id"]):
            raise web.HTTPNotFound(text="no such pin")
        return web.json_response({"ok": True})

    async def session_messages(request: web.Request) -> web.Response:
        session = session_of(request)
        messages = sessions.read(session)
        kinds = request.query.get("kinds")
        if kinds:
            wanted = {name.strip() for name in kinds.split(",") if name.strip()}
            messages = [m for m in messages if m["kind"] in wanted]
        before = request.query.get("before")
        if before and before.isdigit():
            messages = messages[: int(before)]
        limit = request.query.get("limit")
        if limit and limit.isdigit():
            messages = messages[-int(limit) :]
        return web.json_response({"session_id": session, "messages": messages, "has_more": False})

    async def session_message(request: web.Request) -> web.Response:
        session = session_of(request)
        found = sessions.message(session, int(request.match_info["n"]))
        if found is None:
            raise web.HTTPNotFound(text="no such message")
        return web.json_response({"session_id": session, "message": found})

    async def session_width(request: web.Request) -> web.Response:
        session = session_of(request)
        width = str((await read_body(request)).get("width", "s"))
        if width not in ("s", "w"):
            raise web.HTTPBadRequest(text="width is s or w")
        found = sessions.patch(session, int(request.match_info["n"]), width=width)
        if found is None:
            raise web.HTTPNotFound(text="no such message")
        return web.json_response({"message": found})

    async def session_clear(request: web.Request) -> web.Response:
        session = session_of(request)
        idle()
        sessions.clear(session)
        pins.drop_session(session)
        core.history.clear()
        core.state.emit("sessions", active=session)
        return web.json_response({"ok": True})

    async def session_message_delete(request: web.Request) -> web.Response:
        session = session_of(request)
        idle()
        n = int(request.match_info["n"])
        if sessions.message(session, n) is None:
            raise web.HTTPNotFound(text="no such message")
        sessions.delete_messages(session, [n])
        pins.drop_session(session)
        core.history.clear()
        core.hydrate(sessions.for_model(session))
        core.state.emit("sessions", active=session)
        return web.json_response({"ok": True})

    async def session_messages_delete(request: web.Request) -> web.Response:
        session = session_of(request)
        idle()
        data = await read_body(request)
        raw = data.get("indices")
        if not isinstance(raw, list) or not all(
            isinstance(i, int) and not isinstance(i, bool) for i in raw
        ):
            raise web.HTTPBadRequest(text="indices must be a list of integers")
        sessions.delete_messages(session, raw)
        pins.drop_session(session)
        core.history.clear()
        core.hydrate(sessions.for_model(session))
        core.state.emit("sessions", active=session)
        return web.json_response({"ok": True})

    async def session_message_edit(request: web.Request) -> web.Response:
        session = session_of(request)
        idle()
        n = int(request.match_info["n"])
        data = await read_body(request)
        text = str(data.get("text", "")).strip()
        if not text:
            raise web.HTTPBadRequest(text="nothing was said")
        if sessions.message(session, n) is None:
            raise web.HTTPNotFound(text="no such message")
        if bool(data.get("resend", False)):
            sessions.truncate(session, n)
            core.history.clear()
            core.hydrate(sessions.for_model(session))
            core.state.emit("sessions", active=session)
            person = sessions.add(session, "user", text, channel="screen")
            core.hear(Message(text=text, channel="screen"))
            return web.json_response({"ok": True, "session_id": session, "message": person})
        updated = sessions.edit_message(session, n, text, truncate_after=False)
        core.history.clear()
        core.hydrate(sessions.for_model(session))
        core.state.emit("sessions", active=session)
        return web.json_response({"ok": True, "message": updated})

    async def session_upload(request: web.Request) -> web.Response:
        session = session_of(request)
        data = await request.read()
        if not data:
            raise web.HTTPBadRequest(text="an empty file")
        return web.json_response(sessions.store(session, request.query.get("name", "file"), data))

    async def session_file(request: web.Request) -> web.StreamResponse:
        found = sessions.stored(session_of(request), request.match_info["file"])
        if found is None:
            raise web.HTTPNotFound(text="no such file")
        meta, path = found
        shown = "inline" if meta["kind"] in ("image", "audio", "video") else "attachment"
        content_type = (
            (mimetypes.guess_type(meta["name"])[0] or "application/octet-stream")
            if shown == "inline"
            else "application/octet-stream"
        )
        return web.FileResponse(
            path,
            headers={
                "Content-Disposition": f"{shown}; filename*=UTF-8''{quote(meta['name'])}",
                "Content-Type": content_type,
                "X-Content-Type-Options": "nosniff",
            },
        )

    app.add_routes(
        [
            web.get("/api/sessions", sessions_list),
            web.post("/api/sessions", session_new),
            web.post("/api/sessions/{id}/open", session_open),
            web.post("/api/sessions/{id}/rename", session_rename),
            web.post("/api/sessions/{id}/meta", session_meta),
            web.delete("/api/sessions/{id}", session_delete),
            web.post("/api/sessions/{id}/clear", session_clear),
            web.get("/api/sessions/{id}/turns", session_turns),
            web.get("/api/pins", pins_list),
            web.post("/api/pins", pin_add),
            web.delete("/api/pins/{id}", pin_remove),
            web.get("/api/sessions/{id}/messages", session_messages),
            web.post("/api/sessions/{id}/messages/delete", session_messages_delete),
            web.get("/api/sessions/{id}/messages/{n:\\d+}", session_message),
            web.delete("/api/sessions/{id}/messages/{n:\\d+}", session_message_delete),
            web.post("/api/sessions/{id}/messages/{n:\\d+}/edit", session_message_edit),
            web.post("/api/sessions/{id}/messages/{n:\\d+}/width", session_width),
            web.post("/api/sessions/{id}/files", session_upload),
            web.get("/api/sessions/{id}/files/{file}", session_file),
        ]
    )
