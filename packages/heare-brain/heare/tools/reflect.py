"""Background ``reflect`` pass over recent facts, profile, and local skills.

Synthesizes recurring patterns into durable ``MemoryTool`` updates and
procedural ``SKILL.md`` files without bypassing threat scanning or limits.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from heare.tools import skills as skills_tool
from heare.tools.memory import MemoryTool

logger = logging.getLogger("heare.tools.reflect")


class _ProfileUpdate(BaseModel):
    target: Literal["user", "threads", "goals"]
    action: Literal["add", "replace", "remove"] = "add"
    content: str = ""
    old_text: str = ""


class _SkillDraft(BaseModel):
    name: str
    description: str
    content: str
    category: str = ""


class ReflectOutput(BaseModel):
    """Structured output returned by a background reflection pass."""

    profile_updates: list[_ProfileUpdate] = Field(default_factory=list)
    skills: list[_SkillDraft] = Field(default_factory=list)


@dataclass(frozen=True)
class ReflectResult:
    profile_applied: int = 0
    skills_applied: int = 0
    error: str | None = None


async def reflect_once(
    chat: Any,
    *,
    profile: Any,
    facts: Any,
    skills_dir: Path,
) -> ReflectResult:
    """Run one structured reflection pass and apply safe memory/skill updates."""
    recent_facts = facts.current()[:15] if facts is not None else []
    if not recent_facts:
        return ReflectResult()

    facts_text = "\n".join(f"- [{f.subject}.{f.predicate}] {f.value}" for f in recent_facts)
    prof_text = profile.render() if profile is not None else ""
    skills_idx = skills_tool.render_index(skills_dir, max_chars=512)

    messages = [
        {
            "role": "system",
            "content": (
                "You are running a quiet background reflection pass. "
                "Distill only durable, non-duplicate profile updates or reusable "
                "procedural skills. Return empty lists if nothing new needs saving."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Recent confirmed facts:\n{facts_text}\n\n"
                f"Current profile:\n{prof_text or '(empty)'}\n\n"
                f"Existing local skills:\n{skills_idx or '(none)'}"
            ),
        },
    ]

    try:
        out: ReflectOutput = await chat.structured(messages, ReflectOutput)
    except Exception as exc:
        logger.warning("reflect pass failed: %s", exc)
        return ReflectResult(error=str(exc))

    mem = MemoryTool(profile, facts)
    profile_applied = 0
    for item in out.profile_updates[:5]:
        res = json.loads(
            await mem.run(
                {
                    "target": item.target,
                    "action": item.action,
                    "content": item.content,
                    "old_text": item.old_text,
                }
            )
        )
        if res.get("ok"):
            profile_applied += 1

    skills_applied = 0
    existing = {s.name for s in skills_tool.list_skills(skills_dir)}
    for sk in out.skills[:3]:
        action = "update" if sk.name.strip().lower() in existing else "create"
        res = json.loads(
            await skills_tool.run(
                skills_dir,
                {
                    "action": action,
                    "name": sk.name,
                    "category": sk.category,
                    "description": sk.description,
                    "content": sk.content,
                },
            )
        )
        if res.get("ok"):
            skills_applied += 1

    return ReflectResult(profile_applied=profile_applied, skills_applied=skills_applied)
