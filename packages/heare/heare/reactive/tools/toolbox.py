"""The catalog of model tools: plugin features plus skills offered by parts.

Built-in abilities live in ``heare.features`` and are wired by ``PluginHost``;
the catalog still collects skills advertised by connected parts, and the
gates (tier, acknowledging, lookup) that the conversation and agent loops ask.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from heare.reactive.tools import memory as memory_tool
from heare.reactive.tools.ports import Bodies

logger = logging.getLogger("heare.reactive.tools")


class Toolbox:
    def __init__(
        self,
        *,
        bodies: Callable[[], Bodies | None] = lambda: None,
        profile: Any | None = None,
        facts: Any | None = None,
    ) -> None:
        self._bodies = bodies
        self._memory_tool = (
            memory_tool.MemoryTool(profile, facts)
            if (profile is not None or facts is not None)
            else None
        )
        self._body_effects: dict[str, str] = {}
        self._body_tiers: dict[str, str] = {}
        self._whitelist: frozenset[str] | None = None
        self._plugin_tools: Any | None = None

    def set_plugin_tools(self, provider: Any | None) -> None:
        """Attach externally discovered tools (the plugin kernel host)."""
        self._plugin_tools = provider

    def view(self, whitelist: frozenset[str] | None = None) -> Toolbox:
        """Return a lightweight bound view with isolated per-turn metadata."""
        clone = object.__new__(Toolbox)
        clone._bodies = self._bodies
        clone._memory_tool = self._memory_tool
        clone._body_effects = dict(self._body_effects)
        clone._body_tiers = dict(self._body_tiers)
        clone._plugin_tools = self._plugin_tools
        if whitelist is not None:
            wl = frozenset(whitelist)
            clone._whitelist = (
                self._whitelist & wl if self._whitelist is not None else wl
            )
        else:
            clone._whitelist = self._whitelist
        return clone

    def reset_turn(self) -> None:
        if self._memory_tool is not None:
            self._memory_tool.reset_turn()

    def verbs(
        self, toolset: str | None = None
    ) -> dict[str, tuple[dict, Callable[[dict], Awaitable[str]]]]:
        verbs: dict[str, tuple[dict, Callable[[dict], Awaitable[str]]]] = {}
        bodies = self._bodies()
        effects: dict[str, str] = {}
        tiers: dict[str, str] = {}
        if bodies is not None:
            for pid, entry in sorted(bodies.skilled().items()):
                part_label = str(entry.get("name") or pid)
                pid_slug = re.sub(r"[^a-zA-Z0-9]+", "_", pid).strip("_").lower() or "part"
                part_slug = (
                    re.sub(r"[^a-zA-Z0-9]+", "_", part_label).strip("_").lower()
                    or pid_slug
                )
                for skill in entry.get("skills") or []:
                    sname = str(skill.get("name") or "").strip()
                    if not sname:
                        continue
                    skill_slug = re.sub(r"[^a-zA-Z0-9]+", "_", sname).strip("_").lower()
                    tname = f"mcp__{part_slug}__{skill_slug}"
                    if tname in verbs:
                        tname = f"mcp__{pid_slug}__{skill_slug}"
                    effect = str(skill.get("effect") or "read")
                    effects[tname] = effect
                    tier = str(skill.get("tier") or "").strip().lower()
                    if tier:
                        tiers[tname] = tier
                    params = (
                        skill.get("params")
                        if isinstance(skill.get("params"), dict)
                        else {"type": "object", "properties": {}}
                    )
                    about = str(skill.get("about") or sname)
                    schema = {
                        "type": "function",
                        "function": {
                            "name": tname,
                            "description": f"[{part_label} · effect={effect}] {about}",
                            "parameters": params,
                        },
                    }

                    async def _call_skill(
                        arguments: dict, _pid: str = pid, _sname: str = sname
                    ) -> str:
                        b = self._bodies()
                        if b is None:
                            return "No bodies are connected now."
                        ans = await b.call(
                            _pid,
                            _sname,
                            arguments if isinstance(arguments, dict) else {},
                        )
                        res = ans.get("result")
                        txt = (
                            res
                            if isinstance(res, str)
                            else json.dumps(res, ensure_ascii=False)
                        )
                        return txt if ans.get("ok") else f"Failed: {txt}"

                    verbs[tname] = (schema, _call_skill)

        self._body_effects = effects
        self._body_tiers = tiers

        if self._plugin_tools is not None:
            verbs.update(self._plugin_tools.plugin_verbs())
            self._body_tiers.update(self._plugin_tools.plugin_tiers())
            self._body_effects.update(self._plugin_tools.plugin_effects())

        if toolset and toolset != "all":
            allowed = self.allowed_names(toolset)
            if allowed is not None:
                verbs = {
                    k: v
                    for k, v in verbs.items()
                    if k in allowed
                    or (
                        k.startswith("mcp__")
                        and (
                            toolset in ("voice", "work")
                            or (
                                toolset == "research"
                                and self._resolve_tier(tiers, effects, k) == "read"
                            )
                        )
                    )
                }
        if self._whitelist is not None:
            verbs = {k: v for k, v in verbs.items() if k in self._whitelist}
        return verbs

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> str:
        """Invoke a tool by name, respecting this view's whitelist."""
        if self._whitelist is not None and name not in self._whitelist:
            return f"Tool '{name}' is not allowed in this view."
        entry = self.verbs().get(name)
        if entry is None:
            return f"Unknown tool: {name}"
        _schema, handler = entry
        return str(await handler(arguments if isinstance(arguments, dict) else {}))

    def requires_approval(self, name: str) -> bool:
        return name in self.acknowledging() or self.tier(name) in ("write", "exec")

    def gate_required(self, name: str) -> bool:
        return self.tier(name) in ("write", "exec")

    @staticmethod
    def _resolve_tier(
        tiers: dict[str, str], effects: dict[str, str], name: str
    ) -> str:
        declared = tiers.get(name, "")
        if declared in ("write", "exec"):
            return declared
        if declared == "none":
            return ""
        effect = effects.get(name)
        if effect == "exec":
            return "exec"
        if effect == "change":
            return "write"
        if effect == "read":
            return "read"
        return ""

    def tier(self, name: str) -> str:
        tier = self._resolve_tier(self._body_tiers, self._body_effects, name)
        if not tier and self._plugin_tools is not None:
            tier = self._plugin_tools.plugin_tiers().get(name, "")
        return tier

    async def cancel(self, task: Any) -> bool:
        return await self._ask_part(task, "stop", {})

    async def steer(self, task: Any, text: str) -> bool:
        return await self._ask_part(task, "steer", {"text": text})

    async def interrupt(self, task: Any) -> bool:
        return await self._ask_part(task, "interrupt", {})

    async def _ask_part(self, task: Any, skill: str, args: dict) -> bool:
        bodies = self._bodies()
        if bodies is None:
            return False
        pid = str(getattr(task, "executor", "") or "")
        entry = bodies.skilled().get(pid) or {}
        names = {
            str(s.get("name") or "")
            for s in entry.get("skills") or []
            if isinstance(s, dict)
        }
        if skill not in names:
            return False
        try:
            answer = await bodies.call(pid, skill, args)
        except Exception:
            logger.exception(
                "could not ask %s to %s task %s",
                pid, skill, getattr(task, "id", "?"),
            )
            return False
        return bool(answer.get("ok")) if isinstance(answer, dict) else False

    def allowed_names(self, toolset: str | None) -> frozenset[str] | None:
        if not toolset or toolset == "all":
            return None
        if self._plugin_tools is not None:
            return frozenset(self._plugin_tools.plugin_allowed(toolset))
        return frozenset()

    def acknowledging(self) -> set[str]:
        if self._plugin_tools is None:
            return set()
        return set(self._plugin_tools.plugin_acknowledging())

    def read_only(self, name: str) -> bool:
        return self.tier(name) == "read"

    def lookup(self, name: str) -> bool:
        if self._plugin_tools is not None and name in self._plugin_tools.plugin_names():
            return True
        return self.tier(name) == "read"
