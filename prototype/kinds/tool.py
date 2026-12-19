"""Kind 'tool': capabilities the model may call."""

from __future__ import annotations

import re

NAME = "tool"
CONTRACT = 1
SECTION = "tools"
FORM = "list"

_NAME = re.compile(r"^[a-z][a-z0-9_]{1,48}$")
_EFFECTS = ("local", "change", "exec")


def check(item) -> dict:
    if not isinstance(item, dict):
        raise ValueError("a tool must be a dict")
    name = str(item.get("name") or "")
    if not _NAME.fullmatch(name):
        raise ValueError(f"bad tool name {name!r}")
    about = str(item.get("about") or "").strip()
    if not about:
        raise ValueError(f"tool {name!r}: about is required")
    params = item.get("params") or {"type": "object", "properties": {}}
    if not isinstance(params, dict) or params.get("type") != "object":
        raise ValueError(f"tool {name!r}: params must be a JSON-schema object")
    effect = str(item.get("effect", "local"))
    if effect not in _EFFECTS:
        raise ValueError(f"tool {name!r}: effect must be one of {_EFFECTS}")
    run = item.get("run")
    if not callable(run):
        raise ValueError(f"tool {name!r}: run must be callable")
    return {
        "name": name,
        "about": about,
        "params": params,
        "effect": effect,
        "within": float(item.get("within", 30.0)),
        "run": run,
    }


def attach(ctx, item: dict) -> None:
    full = f"{ctx.feature.name}.{item['name']}"
    ctx.publish("model.tool", {
        "name": full,
        "description": item["about"],
        "parameters": item["params"],
    })
    ctx.expose(full, item["run"], effect=item["effect"], timeout=item["within"])
