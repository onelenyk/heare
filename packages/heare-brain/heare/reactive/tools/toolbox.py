"""The catalog of abilities the model may call, assembled outside the core.

The core knows the shape of a tool (``heare.core.forms.Tools``) and runs
whichever one is offered; what the tools are, and when each may be
offered, lives here.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from heare.core.forms import Memory, Task
from heare.core.i18n import _
from heare.core.state import State
from heare.reactive.tools import hands as hand_tools
from heare.reactive.tools import memory as memory_tool
from heare.reactive.tools import reminders as reminder_tools
from heare.reactive.tools import schemas
from heare.reactive.tools import session_search as session_search_tool
from heare.reactive.tools import skills as skills_tool
from heare.reactive.tools import web as web_tool
from heare.reactive.tools.ports import Bodies, Plans, Reminders
from heare.reactive.tools.schemas import (
    _MEMORY,
    _MERGE_PLANS,
    _PIN,
    _PLANS,
    _READ_BODY,
    _CONTINUE,
    _PLAN,
    _SCHEDULE_WAKEUP,
    _SEND_MESSAGE,
    _SESSION_SEARCH,
    _SESSIONS,
    _SKILLS,
    _STOP,
    _UNDO,
    _WEB_FETCH,
    _WEB_SEARCH,
)

TOOLSETS: dict[str, frozenset[str]] = {
    "voice": frozenset({
        "session_search", "memory", "skills", "schedule_wakeup",
        "web_search", "web_fetch", "delegate", "stop_work",
        "read_body", "plans", "merge_plans", "pin",
    }),
    "research": frozenset({
        "session_search", "skills", "web_search", "web_fetch", "read_body",
    }),
    "minimal": frozenset({
        "session_search", "web_search", "plans",
    }),
}


class Toolbox:
    def __init__(
        self,
        *,
        memory: Memory | None,
        state: State,
        delegate: Callable[[str, bool, str], Task],
        stop: Callable[[], int],
        undo: Callable[[str], Task] | None = None,
        plan: Callable[[str, str], Task] | None = None,
        recent: Callable[[str], Task] | None = None,
        continue_work: Callable[[str, str, str, bool], Task] | None = None,
        words: Any | Callable[[], Any],
        has_executors: Callable[[], bool],
        reminders: Reminders | None = None,
        now: Callable[[], float] = time.time,
        hands: Callable[[], list[tuple[str, str, str, str]]] = lambda: [],
        bodies: Callable[[], Bodies | None] = lambda: None,
        plans: Plans | None = None,
        pins: object | None = None,
        profile: Any | None = None,
        facts: Any | None = None,
        skills_dir: Path | None = None,
        record_said: Callable[[str, str], Awaitable[None]] | None = None,
        await_task: Callable[[int, float], Awaitable[Task | None]] | None = None,
        inline_wait_s: float = 0.0,
    ) -> None:
        self._memory = memory
        self._state = state
        self._start = delegate
        self._stop = stop
        self._undo = undo
        self._plan = plan
        self._recent = recent
        self._continue = continue_work
        self._words = words
        self._has_executors = has_executors
        self._reminders = reminders
        self._now = now
        self._hands = hands
        self._bodies = bodies
        self._plans = plans
        self._pins = pins
        self._memory_tool = (
            memory_tool.MemoryTool(profile, facts)
            if (profile is not None or facts is not None)
            else None
        )
        self._skills_dir = Path(skills_dir) if skills_dir is not None else None
        self._record_said = record_said
        self._await_task = await_task
        self._inline_wait_s = inline_wait_s
        self._sent_in_turn = 0
        self._body_effects: dict[str, str] = {}

    def reset_turn(self) -> None:
        self._sent_in_turn = 0
        if self._memory_tool is not None:
            self._memory_tool.reset_turn()

    def verbs(
        self, toolset: str | None = None
    ) -> dict[str, tuple[dict, Callable[[dict], Awaitable[str]]]]:
        verbs: dict[str, tuple[dict, Callable[[dict], Awaitable[str]]]] = {}
        if self._memory is not None:
            verbs["session_search"] = (_SESSION_SEARCH, self._run_session_search)
        if self._memory_tool is not None:
            verbs["memory"] = (_MEMORY, self._memory_tool.run)
        if self._skills_dir is not None:
            verbs["skills"] = (_SKILLS, self._run_skills)
        verbs["web_search"] = (_WEB_SEARCH, self._run_web_search)
        verbs["web_fetch"] = (_WEB_FETCH, self._run_web_fetch)
        verbs["send_message"] = (_SEND_MESSAGE, self._run_send_message)
        if self._has_executors():
            verbs["delegate"] = (schemas.delegate(self._hands()), self._run_delegate)
            if self._undo is not None:
                verbs["undo"] = (_UNDO, self._run_undo)
            if self._plan is not None:
                verbs["plan"] = (_PLAN, self._run_plan)
            if self._recent is not None:
                verbs["recent_work"] = (_SESSIONS, self._run_recent)
            if self._continue is not None:
                verbs["continue_work"] = (_CONTINUE, self._run_continue)
        if any(task.status == "running" for task in self._state.tasks.values()):
            verbs["stop_work"] = (_STOP, self._run_stop)
        if self._plans is not None:
            verbs["plans"] = (_PLANS, self._run_plans)
            verbs["merge_plans"] = (_MERGE_PLANS, self._run_merge_plans)
        if self._reminders is not None:
            verbs["schedule_wakeup"] = (_SCHEDULE_WAKEUP, self._run_schedule_wakeup)
        bodies = self._bodies()
        self._body_effects = {}
        if bodies is not None:
            skilled = bodies.skilled()
            if any(
                s["effect"] == "read"
                for entry in skilled.values() for s in entry["skills"]
            ):
                verbs["read_body"] = (_READ_BODY, self._run_read_body)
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
                    self._body_effects[tname] = effect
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
        if self._pins is not None:
            verbs["pin"] = (_PIN, self._run_pin)
        if toolset and toolset != "all":
            allowed = self.allowed_names(toolset)
            if allowed is not None:
                return {
                    k: v for k, v in verbs.items()
                    if k in allowed or (toolset == "voice" and k.startswith("mcp__"))
                }
        return verbs

    def requires_approval(self, name: str) -> bool:
        """Whether a tool needs approval_gate before running (acknowledging or change body skill)."""
        return name in self.acknowledging() or self._body_effects.get(name) == "change"

    def allowed_names(self, toolset: str | None) -> frozenset[str] | None:
        if not toolset or toolset == "all":
            return None
        return TOOLSETS.get(toolset)

    def acknowledging(self) -> set[str]:
        return {"delegate", "undo", "plan", "recent_work", "continue_work",
                "stop_work", "schedule_wakeup", "merge_plans"}

    def read_only(self, name: str) -> bool:
        return name in {"session_search", "web_search", "web_fetch", "read_body", "plans"}

    def lookup(self, name: str) -> bool:
        return name in {
            "session_search", "memory", "skills", "web_search", "web_fetch",
            "schedule_wakeup", "send_message", "read_body", "pin", "plans",
            "merge_plans",
        }

    async def _run_web_search(self, arguments: dict) -> str:
        return await web_tool.web_search(arguments)

    async def _run_web_fetch(self, arguments: dict) -> str:
        return await web_tool.web_fetch(arguments)

    async def _run_send_message(self, arguments: dict) -> str:
        text = str(arguments.get("text") or "").strip()
        if not text:
            return "Empty message ignored."
        if self._sent_in_turn >= 20:
            return "Message limit (20) reached for this turn."
        self._sent_in_turn += 1
        self._state.emit("said", text=text, channel="chat")
        if self._record_said is not None:
            await self._record_said(text, "chat")
        return f"Sent ({self._sent_in_turn})."

    async def _run_session_search(self, arguments: dict) -> str:
        return await session_search_tool.run(self._memory, arguments)

    async def _run_skills(self, arguments: dict) -> str:
        assert self._skills_dir is not None
        return await skills_tool.run(self._skills_dir, arguments)

    async def _run_pin(self, arguments: dict) -> str:
        store = self._pins
        message = str(arguments.get("message", "")).strip()
        title = str(arguments.get("title", "")).strip()
        line = str(arguments.get("line", "")).strip()
        kind = str(arguments.get("kind", "")).strip()
        if message == "now":
            store.claim_self(store._sessions.active)
            return "I will pin it when I say it."
        found = store.resolve(message)
        if found is None:
            return "I could not find that message."
        session, _, _n = found.rpartition("/")
        try:
            store.add(session, found, by="model", title=title, line=line, kind=kind)
        except OverflowError:
            return "The dock is full; unpin something first."
        except LookupError:
            return "I could not find that message."
        except ValueError:
            return "That message cannot be pinned."
        return f"Pinned. There are {len(store.all())} in the dock."

    async def _run_delegate(self, arguments: dict) -> str:
        words = self._words() if callable(self._words) else self._words
        return await hand_tools.delegate(
            self._start, self._state, words, arguments,
            await_task=self._await_task,
            inline_wait_s=self._inline_wait_s,
        )

    async def _run_undo(self, arguments: dict) -> str:
        assert self._undo is not None
        return await hand_tools.undo(self._undo, self._hands(), arguments)

    async def _run_plan(self, arguments: dict) -> str:
        assert self._plan is not None
        return await hand_tools.plan(self._plan, self._hands(), arguments)

    async def _run_recent(self, arguments: dict) -> str:
        assert self._recent is not None
        return await hand_tools.recent(self._recent, self._hands(), arguments)

    async def _run_continue(self, arguments: dict) -> str:
        assert self._continue is not None
        return await hand_tools.continuing(
            self._continue, self._hands(), arguments)

    async def _run_read_body(self, arguments: dict) -> str:
        bodies = self._bodies()
        if bodies is None:
            return "No bodies are connected now."
        part = str(arguments.get("part", "")).strip()
        skill = str(arguments.get("skill", "")).strip()
        args = arguments.get("args") if isinstance(arguments.get("args"), dict) else {}
        found = [(pid, entry) for pid, entry in bodies.skilled().items()
                 if part in (pid, entry.get("name"))]
        if not found:
            return f"No body «{part}» is connected now."
        if len(found) > 1:
            return f"Several bodies are called «{part}»: " + ", ".join(pid for pid, _ in found) + ". Ask which."
        pid, entry = found[0]
        known = next((s for s in entry["skills"] if s["name"] == skill), None)
        if known is None:
            return f"«{part}» has no skill «{skill}»."
        if known["effect"] != "read":
            return "This skill changes something: the hands do it, through delegate."
        answer = await bodies.call(pid, skill, args)
        result = answer.get("result")
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        return text if answer.get("ok") else f"Could not read it: {text}"

    async def _run_plans(self, arguments: dict) -> str:
        plans = self._plans.plans() if self._plans is not None else []
        if not plans:
            return "Nothing is on your mind."
        return "\n".join(
            f"{plan['id']} · {plan['label']} ({plan.get('state', 'alive')}, "
            f"said {plan['said']})"
            for plan in plans
        )

    async def _run_merge_plans(self, arguments: dict) -> str:
        if self._plans is None:
            return _("No plans are open.")
        keep = str(arguments.get("keep") or "")
        drop = str(arguments.get("drop") or "")
        label = str(arguments.get("label") or "")
        return _("Merged.") if self._plans.merge_plans(keep, drop, label) else _("No such plan.")

    async def _run_stop(self, arguments: dict) -> str:
        return _("Stopped.") if self._stop() else _("Nothing was running.")

    async def _run_remind(self, arguments: dict) -> str:
        return await reminder_tools.remind(
            self._reminders, self._now(), arguments
        )

    async def _run_list_reminders(self, arguments: dict) -> str:
        return await reminder_tools.listed(self._reminders, self._now())

    async def _run_cancel_reminder(self, arguments: dict) -> str:
        return await reminder_tools.cancel(self._reminders, arguments)

    async def _run_schedule_wakeup(self, arguments: dict) -> str:
        return await reminder_tools.schedule_wakeup(
            self._reminders, self._now(), arguments
        )

