"""Loop 2: silent background chat analyst enriching ``working_notes["analyst"]``."""

from __future__ import annotations

from heare.reactive.loops.spec import LoopContext, LoopSpec


_SYNTHETIC_PREFIXES = ("[work]", "[factcheck]", "[analyst]")


def _should_run(ctx: LoopContext) -> bool:
    recent = ctx.recent_messages(4)
    if not recent:
        return False
    last_user = next(
        (str(m.get("content") or "").strip() for m in reversed(recent) if m.get("role") == "user"),
        "",
    )
    if not last_user or last_user.startswith(_SYNTHETIC_PREFIXES):
        return False
    return len(last_user.split()) >= 4


LOOPS: tuple[LoopSpec, ...] = (
    LoopSpec(
        name="analyst",
        description="Silently analyzes the ongoing conversation to surface relevant past context or facts.",
        system_prompt=(
            "You are a silent background analyst observing the active conversation.\n"
            "Your job is ONLY to look up helpful background context (past sessions, facts, or web) "
            "when the user mentions a concrete topic, bug, past event, or question that needs lookup.\n"
            "Rules:\n"
            "- Never address the user directly; write concise factual notes (max 3 bullet lines) "
            "for the foreground voice assistant.\n"
            "- If the message is casual chat, greeting, or needs no background lookup, reply with exactly: SILENT"
        ),
        toolset="research",
        triggers=frozenset({"heard"}),
        debounce_s=1.5,
        cooldown_s=15.0,
        max_tool_steps=3,
        should_run=_should_run,
    ),
)
