"""Reminders: a model tool, a timer reaction and a panel in one folder."""

from __future__ import annotations

import time


def _next_at(now: float, hhmm: str) -> float:
    hour, minute = (int(part) for part in hhmm.split(":"))
    local = time.localtime(now)
    target = time.mktime((local.tm_year, local.tm_mon, local.tm_mday, hour, minute, 0, 0, 0, -1))
    if target <= now:
        target += 86400
    return target


async def setup(k):
    store = k.store()

    async def remind(call, args):
        text = str(args.get("text") or "").strip()
        when = str(args.get("when") or "")
        if not text or not when:
            return "A reminder needs text and time (HH:MM)."
        at = _next_at(k.now(), when)
        rid = f"r{int(at)}-{len(store.all())}"
        store.put(rid, {"id": rid, "at": at, "text": text, "to": call.channel or "voice"})
        k.at(at, "reminders.fire", {"id": rid}, call=call)
        return f"Remind at {when}."

    async def fire(call, data):
        item = store.get(data["id"])
        if item is None:
            return
        await k.say(item["text"], to=item["to"], call=call)
        store.remove(item["id"])

    def read_panel():
        rows = sorted(store.all().values(), key=lambda r: r["at"])
        return {"state": "ready", "items": rows}

    async def act(name, value):
        if name == "delete":
            store.remove(str(value))
            return {"ok": True}
        raise ValueError(f"unknown action: {name}")

    return {
        "tools": [{
            "name": "remind",
            "about": "Set a reminder for a local time HH:MM",
            "params": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "when": {"type": "string"},
                },
                "required": ["text", "when"],
            },
            "effect": "local",
            "run": remind,
        }],
        "on": {"reminders.fire": fire},
        "panel": {
            "title": "Reminders",
            "group": "work",
            "read": read_panel,
            "act": act,
        },
        "emits": ["reminders.fire", "say.voice"],
    }
