"""Silent background fact-checker (System 2) watching assistant replies."""

from __future__ import annotations

from heare.reactive.loops.spec import LoopSpec

LOOPS: tuple[LoopSpec, ...] = (
    LoopSpec(
        name="factcheck",
        description="Silent background fact-checker verifying concrete factual claims in assistant replies.",
        system_prompt=(
            "You are a silent background fact-checker (System 2) watching what the voice assistant "
            "just said to the user.\n"
            "Silently verify concrete factual claims (file paths, ports, commands, memories, technical facts) "
            "using your read-only tools.\n"
            "Default to replying with exactly SILENT if the reply is accurate, conversational, "
            "or has no verifiable factual claim.\n"
            "Only output a concise 1-2 sentence correction if you confirmed a real factual mistake with evidence.\n"
            "Never claim that UI cards, pages, or visual renders (show, show_page) failed or are missing — "
            "you only see text transcripts, not UI tool calls."
        ),
        toolset="research",
        triggers=frozenset({"said"}),
        debounce_s=1.0,
        cooldown_s=10.0,
        max_tool_steps=4,
        silent_token="SILENT",
        history_limit=6,
        announce=False,
    ),
)
