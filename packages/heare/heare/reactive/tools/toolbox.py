"""The catalog of abilities the model may call, assembled outside the core.

The core knows the shape of a tool (``heare.core.forms.Tools``) and runs
whichever one is offered; built-in tools self-register via ``TOOLS`` in each
module under ``heare.reactive.tools``.
"""

from __future__ import annotations

import importlib
import json
import logging
import pkgutil
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from heare.core.forms import Memory
from heare.core.state import State
from heare.reactive.tools import memory as memory_tool
from heare.reactive.tools.ports import Bodies, Plans, Reminders
from heare.reactive.tools.spec import ToolContext, ToolSpec

_SKIP_MODULES = frozenset({"__init__", "ports", "spec", "toolbox"})
logger = logging.getLogger("heare.reactive.tools")


def _discover_specs() -> dict[str, ToolSpec]:
    specs: dict[str, ToolSpec] = {}
    pkg_dir = Path(__file__).parent
    for mod_info in sorted(pkgutil.iter_modules([str(pkg_dir)]), key=lambda m: m.name):
        if mod_info.name in _SKIP_MODULES:
            continue
        mod = importlib.import_module(f"heare.reactive.tools.{mod_info.name}")
        for spec in getattr(mod, "TOOLS", ()):
            if spec.name in specs:
                raise ValueError(f"Duplicate tool spec '{spec.name}' in {mod_info.name}")
            specs[spec.name] = spec
    return specs


_SPECS: dict[str, ToolSpec] = _discover_specs()
TOOLSETS: dict[str, frozenset[str]] = {
    ts: frozenset(spec.name for spec in _SPECS.values() if ts in spec.toolsets)
    for ts in sorted({t for spec in _SPECS.values() for t in spec.toolsets})
}
TOOLSETS["work"] = (
    TOOLSETS.get("work", frozenset())
    | TOOLSETS.get("research", frozenset())
    | frozenset({"plans", "merge_plans", "memory"})
)


class Toolbox:
    def __init__(
        self,
        *,
        memory: Memory | None,
        state: State,
        reminders: Reminders | None = None,
        now: Callable[[], float] = time.time,
        bodies: Callable[[], Bodies | None] = lambda: None,
        plans: Plans | None = None,
        pins: object | None = None,
        profile: Any | None = None,
        facts: Any | None = None,
        skills_dir: Path | None = None,
        record_said: Callable[[str, str], Awaitable[None]] | None = None,
        speak_aloud: Callable[[str], Awaitable[str]] | None = None,
        delegate_task: Callable[..., Awaitable[str]] | None = None,
        show: Callable[[dict[str, Any]], Awaitable[str]] | None = None,
        jobs: Any | None = None,
    ) -> None:
        self._bodies = bodies
        self._memory_tool = (
            memory_tool.MemoryTool(profile, facts)
            if (profile is not None or facts is not None)
            else None
        )
        self._ctx = ToolContext(
            memory=memory,
            state=state,
            reminders=reminders,
            now=now,
            plans=plans,
            pins=pins,
            memory_tool=self._memory_tool,
            skills_dir=Path(skills_dir) if skills_dir is not None else None,
            record_said=record_said,
            speak_aloud=speak_aloud,
            delegate_task=delegate_task,
            show=show,
            jobs=jobs,
        )
        self._body_effects: dict[str, str] = {}
        self._body_tiers: dict[str, str] = {}
        self._body_approvals: dict[str, str] = {}
        self._whitelist: frozenset[str] | None = None

    def view(self, whitelist: frozenset[str] | None = None) -> Toolbox:
        """Return a lightweight bound view with isolated per-turn and body metadata."""
        clone = object.__new__(Toolbox)
        clone._bodies = self._bodies
        clone._memory_tool = self._memory_tool
        clone._ctx = replace(self._ctx, sent_in_turn=0)
        clone._body_effects = dict(self._body_effects)
        clone._body_tiers = dict(self._body_tiers)
        clone._body_approvals = dict(self._body_approvals)
        if whitelist is not None:
            wl = frozenset(whitelist)
            clone._whitelist = (
                self._whitelist & wl if self._whitelist is not None else wl
            )
        else:
            clone._whitelist = self._whitelist
        return clone

    def reset_turn(self) -> None:
        self._ctx.sent_in_turn = 0
        if self._memory_tool is not None:
            self._memory_tool.reset_turn()

    def verbs(
        self, toolset: str | None = None
    ) -> dict[str, tuple[dict, Callable[[dict], Awaitable[str]]]]:
        verbs: dict[str, tuple[dict, Callable[[dict], Awaitable[str]]]] = {}
        for spec in _SPECS.values():
            if spec.enabled is not None and not spec.enabled(self._ctx):
                continue

            async def _run_spec(
                arguments: dict, _spec: ToolSpec = spec
            ) -> str:
                return await _spec.run(arguments, self._ctx)

            verbs[spec.name] = (spec.schema(), _run_spec)

        bodies = self._bodies()
        effects: dict[str, str] = {}
        tiers: dict[str, str] = {}
        approvals: dict[str, str] = {}
        if bodies is not None:
            skilled = bodies.skilled()
            for pid, entry in sorted(skilled.items()):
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
                    approval = str(skill.get("approval") or "").strip().lower()
                    if approval:
                        approvals[tname] = approval
                    params = skill.get("params") if isinstance(skill.get("params"), dict) else {
                        "type": "object", "properties": {},
                    }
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
                        ans = await b.call(_pid, _sname, arguments if isinstance(arguments, dict) else {})
                        res = ans.get("result")
                        txt = res if isinstance(res, str) else json.dumps(res, ensure_ascii=False)
                        return txt if ans.get("ok") else f"Failed: {txt}"

                    verbs[tname] = (schema, _call_skill)

        self._body_effects = effects
        self._body_tiers = tiers
        self._body_approvals = approvals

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
        """Whether a tool needs approval before running (acknowledging or a write/exec body skill)."""
        return name in self.acknowledging() or self.tier(name) in ("write", "exec")

    def gate_required(self, name: str) -> bool:
        """Whether the brain's approval_gate asks before this tool runs.

        The tier decides, not the part's self-declared effect: a write or exec
        always reaches the person. A part may not downgrade a write to a read
        by labelling itself ``harmless`` — its own tier still names the action.
        """
        spec = _SPECS.get(name)
        if spec is not None and spec.consent:
            return True
        return self.tier(name) in ("write", "exec")

    @staticmethod
    def _resolve_tier(
        tiers: dict[str, str], effects: dict[str, str], name: str
    ) -> str:
        declared = tiers.get(name, "")
        if declared in ("write", "exec"):
            return declared
        effect = effects.get(name)
        if effect == "exec":
            return "exec"
        if effect == "change":
            return "write"
        if effect == "read":
            return "read"
        return ""

    def tier(self, name: str) -> str:
        """What kind of action a body tool takes: ``read``, ``write``, or ``exec``.

        The declared ``tier`` is the more specific admission; when it names a
        write or exec, it overrides a ``read``/``harmless`` effect so a part
        cannot downgrade its own action.
        """
        return self._resolve_tier(self._body_tiers, self._body_effects, name)

    async def cancel(self, task: Any) -> bool:
        """Ask the part that owns a task to stop it.

        Only a part that advertises a ``stop`` skill is asked; a part without
        one has no way to stop, and saying otherwise would be a lie.
        """
        return await self._ask_part(task, "stop", {})

    async def steer(self, task: Any, text: str) -> bool:
        """Send more words into the running work, through its own part."""
        return await self._ask_part(task, "steer", {"text": text})

    async def interrupt(self, task: Any) -> bool:
        """Cut the running turn short without ending the work."""
        return await self._ask_part(task, "interrupt", {})

    async def _ask_part(self, task: Any, skill: str, args: dict) -> bool:
        """Only a part that advertises the skill is asked; a part without
        one cannot do it, and saying otherwise would be a lie."""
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
        except Exception:  # noqa: BLE001 — a part that cannot be reached did not act
            logger.exception("could not ask %s to %s task %s", pid, skill, getattr(task, "id", "?"))
            return False
        return bool(answer.get("ok")) if isinstance(answer, dict) else False

    def allowed_names(self, toolset: str | None) -> frozenset[str] | None:
        if not toolset or toolset == "all":
            return None
        return TOOLSETS.get(toolset, frozenset())

    def acknowledging(self) -> set[str]:
        return {spec.name for spec in _SPECS.values() if spec.acknowledging}

    def read_only(self, name: str) -> bool:
        spec = _SPECS.get(name)
        if spec is not None and spec.read_only:
            return True
        return self.tier(name) == "read"

    def lookup(self, name: str) -> bool:
        spec = _SPECS.get(name)
        if spec is not None and spec.in_lookup:
            return True
        return self.tier(name) == "read"
