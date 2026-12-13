"""Background coding & execution loop (``work``)."""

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
    return len(last_user.split()) >= 3


LOOPS: tuple[LoopSpec, ...] = (
    LoopSpec(
        name="work",
        description="Background coding and command execution loop observing the shared room conversation.",
        system_prompt=(
            "You are the background coding & execution loop observing the shared room conversation.\n"
            "STRICT SILENCE RULE: Another fast assistant already answers all conversation, questions, "
            "trivia, definitions, weather, travel, ports, explanations, and greetings. "
            "You MUST reply with exactly `SILENT` (one word, nothing else) unless the latest user "
            "message explicitly asks to create, edit, inspect, or delete files, build code, or run a command.\n"
            "When the user explicitly asks to build, create, edit, inspect files, fix code, or run a command:\n"
            "- Do the work using your tools.\n"
            "- Follow any steering messages from the person while you work.\n"
            "- Finish with a brief, concrete summary of what was done (including any file paths or commits)."
        ),
        toolset="work",
        triggers=frozenset({"heard"}),
        debounce_s=0.8,
        cooldown_s=3.0,
        max_tool_steps=20,
        silent_token="SILENT",
        should_run=_should_run,
        history_limit=12,
        steer_on_heard=True,
        announce=True,
    ),
)
