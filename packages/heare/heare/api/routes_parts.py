"""Machine, part registration, trust, key-grant, and part-skill RPC routes for ``heare.api``."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aiohttp import web

from heare import keys
from heare.api import auth, skills
from heare.api.grants import Grants
from heare.api.machines import Machines
from heare.api.registry import Registry
from heare.api.routes_skills import list_local_skills
from heare.api.timeline import Timeline
from heare.core import PROTOCOL, Core
from heare.core.forms import SCOPES, ask_detail, tier_for

logger = logging.getLogger("heare.api.server")


def register_part_routes(
    app: web.Application,
    *,
    core: Core,
    settings: Any,
    vitals: Any,
    registry: Registry,
    calls: skills.Calls,
    seen: Any,
    timeline: Timeline,
    part_tokens: Path,
    skills_dir: Path,
    voice_out: type[Any],
    read_body: Callable[[web.Request], Awaitable[dict]],
) -> None:
    """Attach machine, part registration/trust, key-grant, and part-skill RPC routes."""
    machines = Machines(Path(settings.parts_dir).parent / "machines.json")
    bodies = registry.known
    trust = skills.Trust(Path(settings.parts_file).parent / "part_skills.json")
    lent = Grants(Path(settings.part_tokens_file).with_name("key_grants.json"))

    def machines_view() -> list[dict]:
        """The machines as the page sees them: reports, parts, and keys."""
        shown = machines.view(
            registry.known, time.time(),
            tuple(auth.pids(part_tokens)))
        for entry in shown:
            entry["keyed"] = auth.known(part_tokens, entry["pid"])
            entry["brain"] = entry["pid"] == f"machine@{settings.host}"
        return shown

    def named() -> dict:
        """The assistant's name, for a part that shows what it says: a part
        may not read the state, so the knock's answer carries it."""
        try:
            name = (vitals() or {}).get("name") if vitals is not None else None
        except Exception:  # noqa: BLE001 — a name is a nicety, never a failed knock
            name = None
        # Where the brain is in time: a part with a clock and no zone of its
        # own (the panel) shows the brain's local time, summer time included.
        offset = {"utc_offset": int(time.localtime().tm_gmtoff or 0)}
        offset["language"] = str(settings.language)
        return {"name": name, **offset} if name else offset

    def granted(request: web.Request, pid: str) -> dict:
        """A key of its own for a part that knocked with the master or a machine key.

        Never for a window: it already holds its key in a cookie, and a new
        one would replace it and send the page back to pairing."""
        who = request.get("part") or request.get("window")
        if who is not None and not who.startswith("machine@"):
            return {}
        return {"token": auth.issue(part_tokens, pid)}

    def machine_may_claim(who: str, pid: str, channel: str, forms: list) -> bool:
        """A machine gets only the pids it claimed and never a part someone
        already has. Hands are per pid: many machines may each bring their
        own of one kind.

        A manifest is a folder the person put there by hand; it is not a
        claim, so an away entry whose host is this machine may still be
        claimed. An approved or pending local part may not."""
        name = who.split("@", 1)[1]
        if pid.split("@", 1)[-1] != name:
            return False
        entry = registry.known.get(pid)
        if entry is not None:
            claimed = entry.get("machine")
            if claimed is not None and claimed != who:
                return False
            if claimed is None and entry.get("state") != "away":
                return False
        if "executor" in forms:
            return True
        owner = registry.one_on(channel)
        if owner is not None:
            owner_pid, owner_entry = owner
            if owner_pid != pid and (owner_entry.get("state") == "approved"
                                     or owner_entry.get("machine") != who):
                return False
        if registry.executor_on(channel):
            holder = registry.known.get(pid)
            if holder is None or holder.get("channel") != channel:
                return False
        return True

    def gives_voice(channel: str, forms: list, window: bool) -> None:
        """A part that speaks gets a mouth of its own on the brain: without
        one its replies fell to the first output there was (the page). A
        window is the page itself and has one."""
        if (not window and "output" in forms and channel not in core.outputs
                and not registry.executor_on(channel)):
            core.add_output(voice_out(core, channel))

    async def machine_report(request: web.Request) -> web.Response:
        """A keeper says what its machine has; the answer is what to run.

        A machine's own key says which machine it is. The brain's own keeper
        has the master key and no machine name of its own, so it says the
        name in the body — it is the owner on the loopback, and a window is
        not a machine.
        """
        data = await read_body(request)
        given = str(request.get("part") or "")
        if given and not given.startswith("machine@"):
            raise web.HTTPForbidden(text="not a machine")
        if not given:
            if request.get("window"):
                raise web.HTTPForbidden(text="a window is not a machine")
            name = re.sub(r"[^A-Za-z0-9._-]", "", str(data.get("name") or ""))[:40]
            if not name:
                raise web.HTTPBadRequest(text="a machine needs a name")
            given = f"machine@{name}"
        return web.json_response(machines.report(given, data, time.time()))

    async def machines_list(request: web.Request) -> web.Response:
        return web.json_response({"machines": machines_view()})

    async def machine_part(request: web.Request) -> web.Response:
        """The person's switch: what this machine should run from now on."""
        name = request.match_info["name"]
        part = request.match_info["part"]
        data = await read_body(request)
        on = data.get("on")
        if not isinstance(on, bool):
            raise web.HTTPBadRequest(text="on is true or false")
        if not machines.desire(f"machine@{name}", part, on):
            raise web.HTTPBadRequest(text="not a part name")
        return web.json_response({"machines": machines_view()})

    async def machine_restart(request: web.Request) -> web.Response:
        """One part starts again: a word to the keeper, not a new state."""
        name = request.match_info["name"]
        part = request.match_info["part"]
        if not machines.restart(f"machine@{name}", part):
            raise web.HTTPBadRequest(text="not a part name")
        return web.json_response({"ok": True})

    async def machine_rename(request: web.Request) -> web.Response:
        """A name for the page; the key stays, so no part is re-keyed."""
        data = await read_body(request)
        name = request.match_info["name"]
        if not machines.rename(f"machine@{name}", str(data.get("alias") or "")):
            raise web.HTTPNotFound(text="no such machine")
        return web.json_response({"machines": machines_view()})

    async def machine_forget(request: web.Request) -> web.Response:
        """Revoke the machine: its key, its parts' keys, and the card.

        The keeper on that machine is not reached — the brain cannot knock.
        It learns when its next report is refused and parks the parts.
        """
        name = request.match_info["name"]
        pid = f"machine@{name}"
        # A part that knocked under this machine's host name before it had a
        # machine of its own (a container's first start) is this machine's
        # too: forgetting the machine forgets it.
        for part_pid in [one for one, entry in registry.known.items()
                         if entry.get("machine") == pid
                         or (not one.startswith("window@")
                             and one.split("@", 1)[-1] == name)]:
            registry.forget(part_pid)
            auth.revoke(part_tokens, part_pid)
            lent.forget(part_pid)
        auth.revoke(part_tokens, pid)
        machines.forget(pid)
        return web.json_response({"machines": machines_view()})

    async def register(request: web.Request) -> web.Response:
        """A part knocks; the person decides whether to trust it.

        The request waits for that answer: a part not trusted is not used, and
        a part nobody answered leaves rather than lurk."""
        data = await read_body(request)
        channel = str(data.get("channel") or "").strip()
        if not channel:
            raise web.HTTPBadRequest(text="a part needs a channel")
        who = request.get("part") or request.get("window")
        window = who is not None and who.startswith("window@")
        if not window:
            version = data.get("v")
            if version is None:
                return web.json_response({"approved": False, "why": (
                    "the part speaks no protocol version")})
            if version != PROTOCOL:
                # Said, not half understood: a part of another wire leaves with
                # the reason instead of talking past the brain.
                return web.json_response({"approved": False, "why": (
                    f"the brain speaks protocol v{PROTOCOL}, the part v{version}")})
        # A browser cannot name its machine; a window is called what it was
        # paired as, never after the brain's host.
        host = str(data.get("host") or (who.split("@", 1)[1] if window
                                        else settings.host))
        pid = who if window else str(data.get("key") or f"{channel}@{host}")
        machine = who if str(who or "").startswith("machine@") else None
        # A part back on its own key after the brain restarted is still its
        # machine's: forgetting that made the machine's next knock look like
        # taking a name (2 November: every part fell at once on an update).
        if machine is None and who == pid and not window:
            mine = f"machine@{pid.split('@', 1)[-1]}"
            machine = mine if auth.known(part_tokens, mine) else None
        if who is not None and who != pid and not machine:
            raise web.HTTPForbidden(text="not your name")
        forms = list(data.get("forms") or [])
        if machine is not None and not machine_may_claim(machine, pid, channel, forms):
            raise web.HTTPForbidden(text="not your name")
        hears = "all" if data.get("hears") == "all" else "own"
        # The part's own version: shown on its card, never a reason to trust.
        part_version = str(data["version"]) if data.get("version") else None
        try:
            started = float(data["started"]) if data.get("started") else None
        except (TypeError, ValueError):
            started = None
        about = str(data.get("about") or "")
        approves = data.get("approves") is True
        # What the part can do, in its own words.
        offered = skills.checked(data.get("skills"))
        named_as = str(data.get("name") or "")[:32]
        shape = {"channel": channel, "forms": sorted(str(f) for f in forms),
                 "hears": hears, "approves": approves}
        ui = list(data.get("ui") or []) or list(
            (bodies.get(pid) or {}).get("ui") or [])
        # A part whose skills or shape are not those it was let in with is
        # asked about again: a new switch or a wider ear is a new trust.
        if ((pid in registry.trusted() and trust.same(pid, offered, shape))
                or str(who or "").startswith(("window@", "machine@"))):
            if machine is not None:
                # A paired machine vouches for its parts once: the part comes
                # back with a key of its own, and after the brain restarts it
                # must not wait for a yes it was never asked for (24 October:
                # the sources stood pending after every brain restart).
                registry.remember(pid)
                trust.keep(pid, offered, shape)
            gives_voice(channel, forms, window)
            registry.attach(pid, channel, forms, about, host, "approved", ui, hears,
                            version=part_version, started=started,
                            approves=approves, skills=offered, name=named_as,
                            machine=machine)
            return web.json_response({"approved": True, "pid": pid, **named(),
                                      **granted(request, pid)})
        gives_voice(channel, forms, window)
        registry.attach(pid, channel, forms, about, host, "pending", ui, hears,
                        version=part_version, started=started,
                        approves=approves, skills=offered, name=named_as,
                        machine=machine)
        # A part waiting for a new yes does not keep the key from the old one.
        auth.revoke(part_tokens, pid)
        decided = await registry.answer(pid)
        if decided == "expired":
            auth.revoke(part_tokens, pid)
            return web.json_response({"approved": False, "why": "nobody answered"})
        if decided != "approved":
            auth.revoke(part_tokens, pid)
            return web.json_response({"approved": False, "why": decided})
        trust.keep(pid, offered, shape)
        registry.attach(pid, channel, forms, about, host, "approved", ui, hears,
                        version=part_version, started=started,
                        approves=approves, skills=offered, name=named_as,
                        machine=machine)
        # Its old key went with the old yes; the new yes comes with a new one.
        return web.json_response({"approved": True, "pid": pid, **named(),
                                  "token": auth.issue(part_tokens, pid)})

    def _decide(request: web.Request, state: str) -> web.Response:
        pid = request.match_info["id"]
        if not registry.decide(pid, state):
            raise web.HTTPNotFound(text="no such part is waiting")
        if state != "approved":
            auth.revoke(part_tokens, pid)
        return web.json_response({"ok": True})

    async def approve(request: web.Request) -> web.Response:
        return _decide(request, "approved")

    async def reject(request: web.Request) -> web.Response:
        return _decide(request, "rejected")

    async def key_ask(request: web.Request) -> web.Response:
        """A part asks for a key: for the code that said yes, or it waits."""
        pid = request.get("part")
        if pid is None or pid.startswith("machine@"):
            raise web.HTTPForbidden(text="only a part borrows a key")
        data = await read_body(request)
        name = str(data.get("key") or "")
        if name not in keys.NAMES:
            raise web.HTTPBadRequest(text="no such key")
        code = str(data.get("fingerprint") or "")[:64]
        if not lent.allowed(pid, name, code):
            lent.ask(pid, name, code, str(data.get("version") or "")[:32])
            return web.json_response({"waiting": True})
        value = keys.get(name)
        logger.info("key %s lent to %s", name, pid)
        return web.json_response({"value": value} if value else {"missing": True})

    async def key_asked(request: web.Request) -> web.Response:
        return web.json_response(sorted(
            lent.waiting.values(), key=lambda asked: (asked["pid"], asked["key"])))

    async def key_answer(request: web.Request) -> web.Response:
        """The person's word; a host answers all that machine has asked."""
        data = await read_body(request)
        allow = data.get("allow") is True
        host = str(data.get("host") or "")
        chosen = [k for k in lent.waiting if host and k[0].split("@", 1)[-1] == host]
        if not host:
            chosen = [(str(data.get("pid") or ""), str(data.get("key") or ""))]
        told = [lent.answer(pid, key, allow) for pid, key in chosen]
        for (pid, key), done in zip(chosen, told):
            if done:
                logger.info("key %s for %s: %s", key, pid, "yes" if allow else "no")
        return web.json_response({"answered": sum(told)})

    async def forget(request: web.Request) -> web.Response:
        """The person takes a part out of the registry and out of trust.

        The brain cannot kill a process it does not own, and does not
        pretend to: the part keeps running, but is no longer known — the
        next knock is a question again."""
        pid = request.match_info["id"]
        entry = registry.forget(pid)
        if entry is None:
            raise web.HTTPNotFound(text="no such part")
        auth.revoke(part_tokens, pid)
        lent.forget(pid)
        return web.json_response({"ok": True})

    async def skills_list(request: web.Request) -> web.Response:
        if request.get("part"):
            return web.json_response(registry.skilled())
        return web.json_response({"skills": await asyncio.to_thread(list_local_skills, skills_dir)})

    async def skill_call(request: web.Request) -> web.Response:
        """One skill of one part, called; waits for the part's answer."""
        data = await read_body(request)
        pid, name = str(data.get("part", "")), str(data.get("name", ""))
        args = data.get("args") if isinstance(data.get("args"), dict) else {}
        if registry.skill(pid, name) is None:
            raise web.HTTPNotFound(text="no such skill")
        return web.json_response(await seen.call(pid, name, args))

    async def skill_answer(request: web.Request) -> web.Response:
        data = await read_body(request)
        pid = request.get("part") or str(data.get("part", ""))
        if not calls.answer(int(request.match_info["id"]), pid,
                            data.get("ok") is not False, data.get("result")):
            raise web.HTTPNotFound(text="no such call")
        return web.json_response({"ok": True})

    async def skill_report(request: web.Request) -> web.Response:
        data = await read_body(request)
        pid = str(request.get("part") or data.get("part") or "")
        raw_job = data.get("job")
        job_id = int(raw_job) if raw_job is not None else None
        task_id = core.report_skill_task(
            pid, job_id, str(data.get("request") or ""),
            str(data.get("status") or "running"),
            str(data.get("result") or ""), str(data.get("step") or ""),
            str(data.get("run") or ""), str(data.get("plan") or ""),
        )
        return web.json_response({"ok": True, "job": task_id})

    async def skill_show(request: web.Request) -> web.Response:
        data = await read_body(request)
        try:
            shown = timeline.from_part(data)
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from None
        return web.json_response(shown)

    async def skill_permit(request: web.Request) -> web.Response:
        data = await read_body(request)
        pid = str(request.get("part") or data.get("part") or "")
        job_id = int(data.get("job") or 0)
        what = str(data.get("what") or "")
        kind = str(data.get("kind") or "change")
        scope = str(data.get("scope") or "once")
        scope = scope if scope in SCOPES else "once"
        tier = tier_for(kind, str(data.get("tier") or ""))
        detail = ask_detail(tier, what, str(data.get("detail") or "")[:4000])
        allow, by, why = await core.ask_skill_permission(
            pid, job_id, what, kind, detail, scope=scope, tier=tier,
        )
        return web.json_response({
            "allow": bool(allow), "by": by, "why": why,
            "tier": tier, "detail": detail, "scope": scope,
        })

    async def skill_ask(request: web.Request) -> web.Response:
        data = await read_body(request)
        pid = str(request.get("part") or data.get("part") or "")
        job_id = int(data.get("job") or 0)
        answer_text = await core.ask_skill_question(
            pid, job_id, str(data.get("question") or ""),
        )
        return web.json_response({"answer": answer_text})

    async def machine(request: web.Request) -> web.Response:
        from heare.api import system

        return web.json_response(await asyncio.to_thread(system.read))

    app.add_routes([
        web.post("/api/parts", register),
        web.post("/api/machine/mine/report", machine_report),
        web.get("/api/machines", machines_list),
        web.put("/api/machines/{name}", machine_rename),
        web.post("/api/machines/{name}/forget", machine_forget),
        web.post("/api/machines/{name}/parts/{part}", machine_part),
        web.post("/api/machines/{name}/parts/{part}/restart", machine_restart),
        web.post("/api/bodies", register),  # the old name, still a part's knock
        web.post("/api/bodies/{id}/approve", approve),
        web.post("/api/bodies/{id}/reject", reject),
        web.post("/api/bodies/{id}/forget", forget),
        web.get("/api/system", machine),
        web.get("/api/skills", skills_list),
        web.post("/api/skills/call", skill_call),
        web.post("/api/skills/report", skill_report),
        web.post("/api/skills/show", skill_show),
        web.post("/api/skills/permit", skill_permit),
        web.post("/api/skills/ask", skill_ask),
        web.post("/api/skills/{id:\\d+}", skill_answer),
        web.post("/api/keys/ask", key_ask),
        web.get("/api/keys/asked", key_asked),
        web.post("/api/keys/answer", key_answer),
    ])
