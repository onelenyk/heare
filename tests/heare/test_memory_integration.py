"""The production memory path: a turn, a fact, and a forget.

The stores are wired the way the brain wires them, but with a temporary
root: this is the path the running app takes, not a unit of one module.
"""

from __future__ import annotations

import json
import time

from heare.memory.book import Book
from heare.memory.facts import SQLiteFacts
from heare.memory.journal import Journal
from heare.memory.review import notice
from tests.heare.fakes import Script


async def test_a_turn_becomes_a_confirmed_fact_and_can_be_forgotten(tmp_path):
    journal = Journal(tmp_path / "events")
    facts = SQLiteFacts(tmp_path / "heare.db")
    book = Book(
        tmp_path / "heare.db",
        profile_dir=tmp_path / "memory",
        journal=journal,
        facts=facts,
    )
    try:
        await book.keep("user", "Я люблю каву.", "text")
        await book.keep("assistant", "Добре.", "text")

        ids = [
            event["id"]
            for event in journal.events()
            if event.get("kind") in ("heard", "said")
        ]
        assert len(ids) == 2

        model = Script()
        model.will_say(json.dumps([{
            "predicate": "prefers",
            "value": "каву",
            "text": "You love coffee.",
            "confidence": 0.9,
        }]))
        report = await notice(
            facts,
            journal,
            model,
            state_path=tmp_path / "memory" / "consolidate.json",
            now=time.time(),
        )
        assert report.added == 1

        confirmed = [
            fact
            for fact in facts.current()
            if fact.predicate == "prefers"
        ]
        assert len(confirmed) == 1

        text = await book.always()
        assert "You love coffee." in text

        await book.forget(ids)
        assert journal.tail_messages() == []
        assert facts.current(include_pending=True) == []
        assert "каву" not in await book.recall("каву")
    finally:
        book.close()
