"""Pins: two plain model tools and nothing else."""

from __future__ import annotations


async def setup(k):
    store = k.store()

    async def pin(call, args):
        name = str(args.get("name") or "").strip()
        if not name:
            return "A pin needs a name."
        store.put(name, str(args.get("text") or ""))
        return f"Pinned {name}."

    async def pins(call, args):
        return store.all()

    return {
        "tools": [
            {
                "name": "pin",
                "about": "Pin a short note by name",
                "params": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "text": {"type": "string"}},
                    "required": ["name", "text"],
                },
                "effect": "local",
                "run": pin,
            },
            {
                "name": "pins",
                "about": "List pinned notes",
                "params": {"type": "object", "properties": {}},
                "effect": "local",
                "run": pins,
            },
        ],
    }
