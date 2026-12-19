"""The built-in sections a feature declaration may carry: tools, skills, panel, on, channel, process."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from heare.plugins.channels import CHANNEL_PREFIXES
from heare.plugins.scope import EFFECTS, FeatureState, KindContext

_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{1,48}$")
_CHANNEL_NAME = re.compile(r"^[a-z][a-z0-9_-]*$")
_CHANNEL_FORMS = ("input", "output")
_RESTARTS = ("never", "on-failure", "always")
_TIERS = ("read", "write", "exec", "none")


@dataclass(frozen=True)
class Section:
    form: str
    check: Callable[[Any], dict]
    attach: Callable[[KindContext, dict], None]


def _check_tool(item: Any) -> dict:
    if not isinstance(item, dict):
        raise ValueError("a tool must be a dict")
    name = str(item.get("name") or "")
    if not _TOOL_NAME.fullmatch(name):
        raise ValueError(f"bad tool name {name!r}")
    about = str(item.get("about") or "").strip()
    if not about:
        raise ValueError(f"tool {name!r}: about is required")
    params = item.get("params") or {"type": "object", "properties": {}}
    if not isinstance(params, dict) or params.get("type") != "object":
        raise ValueError(f"tool {name!r}: params must be a JSON-schema object")
    effect = str(item.get("effect", "local"))
    if effect not in EFFECTS:
        raise ValueError(f"tool {name!r}: effect must be one of {EFFECTS}")
    within = float(item.get("within", 30.0))
    if not within > 0:
        raise ValueError(f"tool {name!r}: within must be positive")
    tier = item.get("tier")
    if tier is not None and tier not in ("read", "write", "exec", "none"):
        raise ValueError(f"tool {name!r}: tier must be read, write, exec or none")
    toolsets = item.get("toolsets") or ()
    if not isinstance(toolsets, (list, tuple)) or any(
        not isinstance(one, str) or not one.strip() for one in toolsets
    ):
        raise ValueError(f"tool {name!r}: toolsets must be a list of names")
    model = item.get("model")
    if model is not None and (not isinstance(model, str) or not _TOOL_NAME.fullmatch(model)):
        raise ValueError(f"tool {name!r}: model name is invalid")
    acknowledging = bool(item.get("acknowledging", False))
    run = item.get("run")
    if not callable(run):
        raise ValueError(f"tool {name!r}: run must be callable")
    return {
        "name": name,
        "about": about,
        "params": params,
        "effect": effect,
        "within": within,
        "tier": tier,
        "toolsets": tuple(toolsets),
        "model": model,
        "acknowledging": acknowledging,
        "run": run,
    }


def _attach_tool(ctx: KindContext, item: dict) -> None:
    full = f"{ctx.feature.name}.{item['name']}"
    ctx.publish("model.tool", {
        "name": full,
        "description": item["about"],
        "parameters": item["params"],
        "effect": item["effect"],
        "tier": item["tier"],
        "toolsets": list(item["toolsets"]),
        "model": item["model"],
        "acknowledging": item["acknowledging"],
    })
    ctx.expose(full, item["run"], effect=item["effect"], timeout=item["within"])


def _check_channel(item: Any) -> dict:
    if not isinstance(item, dict):
        raise ValueError("a channel must be a dict")
    name = item.get("name")
    if not isinstance(name, str) or not _CHANNEL_NAME.fullmatch(name):
        raise ValueError(f"bad channel name {name!r}")
    forms = item.get("forms")
    if not isinstance(forms, (list, tuple)) or not forms:
        raise ValueError(f"channel {name!r}: forms must be a non-empty list")
    if any(not isinstance(form, str) or form not in _CHANNEL_FORMS for form in forms):
        raise ValueError(
            f"channel {name!r}: forms must be a subset of {_CHANNEL_FORMS}"
        )
    about = item.get("about", "")
    if not isinstance(about, str):
        raise ValueError(f"channel {name!r}: about must be a string")
    controls = item.get("controls", [])
    if not isinstance(controls, (list, tuple)) or any(
        not isinstance(control, dict) for control in controls
    ):
        raise ValueError(f"channel {name!r}: controls must be a list of dicts")
    return {
        "name": name,
        "forms": list(forms),
        "about": about,
        "controls": list(controls),
    }


def _attach_channel(ctx: KindContext, item: dict) -> None:
    payload = {
        "feature": ctx.feature.name,
        "name": item["name"],
        "forms": list(item["forms"]),
        "about": item["about"],
        "controls": list(item["controls"]),
    }
    declare = getattr(ctx, "declare_channel", None)
    if callable(declare):
        declare(payload)
    else:
        ctx.publish("channel.declared", payload)



def _check_process(item: Any) -> dict:
    if not isinstance(item, dict):
        raise ValueError("a process must be a dict")
    command = item.get("command")
    if not isinstance(command, (list, tuple)) or not command or any(
        not isinstance(part, str) or not part for part in command
    ):
        raise ValueError("process: command must be a non-empty list of strings")
    cwd = item.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        raise ValueError("process: cwd must be a string")
    env = item.get("env", {})
    if not isinstance(env, dict) or any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in env.items()
    ):
        raise ValueError("process: env must be a mapping of strings")
    restart = str(item.get("restart", "never"))
    if restart not in _RESTARTS:
        raise ValueError(f"process: restart must be one of {_RESTARTS}")
    try:
        backoff = float(item.get("backoff", 1.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("process: backoff must be a number") from exc
    if not backoff > 0:
        raise ValueError("process: backoff must be positive")
    try:
        stop_timeout = float(item.get("stop_timeout", 5.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("process: stop_timeout must be a number") from exc
    if not stop_timeout > 0:
        raise ValueError("process: stop_timeout must be positive")
    return {
        "command": list(command),
        "cwd": cwd,
        "env": dict(env),
        "restart": restart,
        "backoff": backoff,
        "stop_timeout": stop_timeout,
    }


def _attach_process(ctx: KindContext, item: dict) -> None:
    ctx.publish("process.declared", {
        "feature": ctx.feature.name,
        "command": list(item["command"]),
        "cwd": item["cwd"],
        "env": dict(item["env"]),
        "restart": item["restart"],
        "backoff": item["backoff"],
        "stop_timeout": item["stop_timeout"],
    })


def _check_skill(item: Any) -> dict:
    if not isinstance(item, dict):
        raise ValueError("a skill must be a dict")
    name = item.get("name")
    if not isinstance(name, str) or not _TOOL_NAME.fullmatch(name):
        raise ValueError(f"bad skill name {name!r}")
    about = str(item.get("about") or "").strip()
    if not about:
        raise ValueError(f"skill {name!r}: about is required")
    params = item.get("params")
    if not isinstance(params, dict) or params.get("type") != "object":
        raise ValueError(f"skill {name!r}: params must be a JSON-schema object")
    run = item.get("run")
    if not callable(run):
        raise ValueError(f"skill {name!r}: run must be callable")
    effect = str(item.get("effect", "local"))
    if effect not in EFFECTS:
        raise ValueError(f"skill {name!r}: effect must be one of {EFFECTS}")
    within = float(item.get("within", 30.0))
    if not within > 0:
        raise ValueError(f"skill {name!r}: within must be positive")
    tier = item.get("tier")
    if tier is not None and tier not in _TIERS:
        raise ValueError(f"skill {name!r}: tier must be read, write, exec or none")
    toolsets = item.get("toolsets", [])
    if not isinstance(toolsets, (list, tuple)) or any(
        not isinstance(one, str) or not one.strip() for one in toolsets
    ):
        raise ValueError(f"skill {name!r}: toolsets must be a list of names")
    acknowledging = bool(item.get("acknowledging", False))
    return {
        "name": name,
        "about": about,
        "params": params,
        "run": run,
        "effect": effect,
        "within": within,
        "tier": tier,
        "toolsets": tuple(toolsets),
        "acknowledging": acknowledging,
    }


def _attach_skill(ctx: KindContext, item: dict) -> None:
    capability = f"{ctx.feature.name}.{item['name']}"
    ctx.publish("model.tool", {
        "name": capability,
        "description": item["about"],
        "parameters": item["params"],
        "effect": item["effect"],
        "tier": item["tier"],
        "toolsets": list(item["toolsets"]),
        "model": f"mcp__{ctx.feature.name}__{item['name']}",
        "acknowledging": item["acknowledging"],
    })
    ctx.expose(capability, item["run"], effect=item["effect"], timeout=item["within"])


def _check_panel(item: Any) -> dict:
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
    effect = str(item.get("effect", "change"))
    if effect not in EFFECTS:
        raise ValueError(f"panel effect must be one of {EFFECTS}")
    order = int(item.get("order", 50))
    return {
        "title": title,
        "group": str(item.get("group") or ""),
        "order": order,
        "read": read,
        "act": act,
        "effect": effect,
        "ui": item.get("ui"),
        "css": item.get("css"),
    }


def _attach_panel(ctx: KindContext, item: dict) -> None:
    read_name = f"{ctx.feature.name}.panel.read"
    act_name = f"{ctx.feature.name}.panel.act"

    def read(call: Any, args: dict) -> Any:
        return item["read"]()

    def act(call: Any, args: dict) -> Any:
        fn = item["act"]
        if fn is None:
            raise ValueError("this panel has no actions")
        return fn(args.get("name"), args.get("value"))

    ctx.expose(read_name, read, effect="local", timeout=5.0)
    ctx.expose(act_name, act, effect=item["effect"], timeout=30.0)
    ctx.publish("page.panel", {
        "id": ctx.feature.name,
        "title": item["title"],
        "group": item["group"],
        "order": item["order"],
        "ui": item["ui"],
        "css": item["css"],
        "read": read_name,
        "act": act_name,
    })


def _check_on(item: Any) -> dict:
    if not isinstance(item, tuple) or len(item) != 2:
        raise ValueError("an 'on' entry must be a (topic, handler) pair")
    topic, run = item
    if not isinstance(topic, str) or not topic:
        raise ValueError("topic must be a non-empty string")
    if not callable(run):
        raise ValueError(f"handler for {topic!r} must be callable")
    return {"topic": topic, "run": run}


def _attach_on(ctx: KindContext, item: dict) -> None:
    topic = item["topic"]
    if (
        not topic.startswith(f"{ctx.feature.name}.")
        and topic != "heard"
        and not topic.startswith(CHANNEL_PREFIXES)
    ):
        raise ValueError(f"{ctx.feature.name}: may not listen to {topic!r}")
    ctx.on(topic, item["run"])


def _check_hook(item: Any) -> dict:
    if not isinstance(item, tuple) or len(item) != 2:
        raise ValueError("a hook entry must be an (event, handler) pair")
    event, run = item
    if not isinstance(event, str) or not event.strip():
        raise ValueError("a hook event must be a non-empty string")
    if not callable(run):
        raise ValueError(f"hook {event!r} must be callable")
    return {"event": event, "run": run}


def _attach_hook(ctx: KindContext, item: dict) -> None:
    ctx.hook(item["event"], item["run"])


SECTIONS: dict[str, Section] = {
    "tools": Section("list", _check_tool, _attach_tool),
    "skills": Section("list", _check_skill, _attach_skill),
    "channel": Section("single", _check_channel, _attach_channel),
    "process": Section("single", _check_process, _attach_process),
    "panel": Section("single", _check_panel, _attach_panel),
    "on": Section("map", _check_on, _attach_on),
    "hooks": Section("map", _check_hook, _attach_hook),
}


def attach_declaration(state: FeatureState, make_ctx: Callable[[], KindContext],
                       declaration: Any) -> None:
    if not isinstance(declaration, dict):
        raise ValueError(f"{state.name}: setup() must return a dict")
    emits = declaration.get("emits") or []
    if not isinstance(emits, (list, tuple)) or not all(isinstance(t, str) for t in emits):
        raise ValueError(f"{state.name}: emits must be a list of topics")
    state.emits = tuple(emits)
    topics: list[str] = []
    for section, value in declaration.items():
        if section == "emits":
            continue
        spec = SECTIONS.get(section)
        if spec is None:
            known = ", ".join(sorted(SECTIONS))
            raise ValueError(f"{state.name}: unknown section {section!r}; known: {known}")
        if spec.form == "single":
            items: list[Any] = [value]
        elif spec.form == "map":
            if not isinstance(value, dict):
                raise ValueError(f"{state.name}: section {section!r} must be a mapping")
            items = list(value.items())
        else:
            if not isinstance(value, (list, tuple)):
                raise ValueError(f"{state.name}: section {section!r} must be a list")
            items = list(value)
        for raw in items:
            normalized = spec.check(raw)
            spec.attach(make_ctx(), normalized)
            if section == "on":
                topics.append(normalized["topic"])
    state.receives = tuple(topics)
