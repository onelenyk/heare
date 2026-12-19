"""Kind 'panel': a small UI panel on the page."""

from __future__ import annotations

import inspect

NAME = "panel"
CONTRACT = 1
SECTION = "panel"
FORM = "single"


def check(item) -> dict:
    if not isinstance(item, dict):
        raise ValueError("a panel must be a dict")
    title = str(item.get("title") or "").strip()
    if not title:
        raise ValueError("panel title is required")
    read = item.get("read")
    if not callable(read):
        raise ValueError("panel needs read()")
    act = item.get("act")
    if act is not None and not callable(act):
        raise ValueError("panel act must be callable")
    return {
        "title": title,
        "group": str(item.get("group") or ""),
        "read": read,
        "act": act,
        "ui": item.get("ui"),
    }


def attach(ctx, item: dict) -> None:
    read_name = f"{ctx.feature.name}.panel.read"
    act_name = f"{ctx.feature.name}.panel.act"

    def read(call, args):
        return item["read"]()

    async def act(call, args):
        fn = item["act"]
        if fn is None:
            raise ValueError("this panel has no actions")
        result = fn(args.get("name"), args.get("value"))
        if inspect.isawaitable(result):
            result = await result
        return result

    ctx.expose(read_name, read, effect="local", timeout=5.0)
    ctx.expose(act_name, act, effect="local", timeout=30.0)
    ctx.publish("page.panel", {
        "id": ctx.feature.name,
        "title": item["title"],
        "group": item["group"],
        "ui": item["ui"],
        "read": read_name,
        "act": act_name,
    })
