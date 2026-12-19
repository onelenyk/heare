"""Kind 'handler': a feature's own reaction to an event or a timer."""

from __future__ import annotations

NAME = "handler"
CONTRACT = 1
SECTION = "on"
FORM = "map"


def check(item) -> dict:
    if not isinstance(item, tuple) or len(item) != 2:
        raise ValueError("an 'on' entry must be a (topic, handler) pair")
    topic, run = item
    if not isinstance(topic, str) or not topic:
        raise ValueError("topic must be a non-empty string")
    if not callable(run):
        raise ValueError(f"handler for {topic!r} must be callable")
    return {"topic": topic, "run": run}


def attach(ctx, item: dict) -> None:
    ctx.on(item["topic"], item["run"])
