"""The laws live in the persona prompt, after the rules and the name."""

from __future__ import annotations

import json

from heare.reactive.agent.prompt import persona
from heare.laws import TEXT


async def test_the_laws_come_after_the_rules_and_the_name(
    tmp_path, monkeypatch
):
    rules = tmp_path / "voice_rules.txt"
    rules.write_text("Be brief.", encoding="utf-8")
    identity = tmp_path / "identity.json"
    identity.write_text(json.dumps({"name": "Дока"}), encoding="utf-8")
    monkeypatch.setattr(persona, "RULES", rules)
    monkeypatch.setattr(persona, "IDENTITY", identity)

    text = await persona.prompt()

    assert TEXT.strip() in text
    assert text.index("Be brief.") < text.index(TEXT.strip())
    assert "Your name is Дока." in text



async def test_the_body_stands_in_the_prompt_with_the_rules_once():
    text = await persona.prompt(parts={"a": {"name": "панель", "state": "approved"}})
    assert "- панель" in text
    assert "not the Mac's screen" in text and text.count("mcp__*") == 1


async def test_the_coding_rules_are_in_the_prompt_and_in_english():
    text = await persona.prompt()
    line = next(
        (ln for ln in text.splitlines() if ln.startswith("Coding:")),
        "",
    )
    assert "read a file before you change it" in line
    assert "smallest edit" in line
    assert "run the project's own check" in line
    assert "report the files you changed and the tests you ran" in line
    assert "Never say work is done until you have verified it" in line
    assert line.isascii(), line
