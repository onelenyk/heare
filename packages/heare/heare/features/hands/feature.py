"""The native hands as a plugin feature.

The hands themselves stay a separate process that knocks on the brain's door
and takes calls; this feature only declares their skills to the plugin kernel
and forwards each call to the part through the ``parts`` surface.  The kernel
sees tools with the same names the part advertised before (``mcp__...``).
"""

from __future__ import annotations

import json
from typing import Any

NAME = "mcp__native_hands"
ABOUT = "Native hands: files, git and shell on this machine as a separate part."
NEEDS = ("parts",)

CHANNEL = "native-hands"


def _effect(skill: dict[str, Any]) -> str:
    if skill.get("tier") == "exec":
        return "exec"
    if skill.get("effect") == "change":
        return "change"
    return "local"


def _toolsets(effect: str) -> list[str]:
    return ["voice", "work", "research"] if effect == "local" else ["voice", "work"]


async def setup(k: Any) -> dict[str, Any]:
    try:
        from heare.native_hands import _NATIVE_SKILLS
    except ImportError:
        return {}

    parts = k.service("parts")
    tools: list[dict[str, Any]] = []
    for skill in _NATIVE_SKILLS:
        skill_name = str(skill["name"])
        effect = _effect(skill)

        async def run(call: Any, args: dict[str, Any],
                      _name: str = skill_name) -> str:
            answer = await parts.call_channel(CHANNEL, _name, args)
            if not isinstance(answer, dict):
                return "Failed: the hands did not answer."
            result = answer.get("result")
            text = (result if isinstance(result, str)
                    else json.dumps(result, ensure_ascii=False))
            return text if answer.get("ok") else f"Failed: {text}"

        tier = str(skill.get("tier") or "")
        if tier not in ("read", "write", "exec"):
            tier = ("exec" if effect == "exec" else
                    "write" if effect == "change" else "read")
        tools.append({
            "name": skill_name,
            "about": str(skill.get("about") or skill_name),
            "params": skill.get("params") or {"type": "object", "properties": {}},
            "effect": effect,
            "within": float(skill.get("within") or 5.0),
            "tier": tier,
            "toolsets": _toolsets(effect),
            "run": run,
        })
    return {"tools": tools}
