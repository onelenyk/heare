"""Forgetting leaves the journal and recall together."""

from __future__ import annotations

import asyncio
import time

from heare.memory import search
from heare.memory.book import Book
from heare.memory.cli import main
from heare.memory.contracts import CONFIRMED, USER_SAID, Fact
from heare.memory.facts import SQLiteFacts
from heare.memory.journal import Journal
from heare.memory.profile import Profile

UNIQUE = "унікальниймаркер"


def _book(tmp_path) -> tuple[Book, Journal]:
    journal = Journal(tmp_path / "events")
    book = Book(
        tmp_path / "heare.db",
        profile_dir=tmp_path / "memory",
        journal=journal,
    )
    return book, journal


async def _one_turn(book: Book, journal: Journal) -> list[str]:
    await book.keep("user", f"Мій {UNIQUE} — синій.", "text")
    await book.keep("assistant", "Запам'ятав.", "text")
    return [
        event["id"]
        for event in journal.events()
        if event.get("kind") in ("heard", "said")
    ]


async def test_forget_removes_the_words_from_the_journal_and_recall(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(search, "NOT_YET_A_MEMORY_S", 0.0)
    book, journal = _book(tmp_path)
    try:
        ids = await _one_turn(book, journal)
        assert UNIQUE in await book.recall(UNIQUE)

        assert await book.forget(ids) == 2

        assert journal.tail_messages() == []
        assert UNIQUE not in await book.recall(UNIQUE)
        assert all(UNIQUE not in str(item) for item in await book.recent(5))

        assert await book.forget(ids) == 0
        assert journal.tail_messages() == []
    finally:
        book.close()


def _seed(tmp_path) -> list[str]:
    async def seed() -> list[str]:
        book, journal = _book(tmp_path)
        try:
            return await _one_turn(book, journal)
        finally:
            book.close()

    return asyncio.run(seed())


def test_the_cli_forgets_ids_in_the_journal_and_in_recall(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(search, "NOT_YET_A_MEMORY_S", 0.0)
    ids = _seed(tmp_path)

    code = main([
        "forget", ids[0],
        "--db", str(tmp_path / "heare.db"),
        "--events", str(tmp_path / "events"),
    ])

    assert code == 0
    assert "Забув 1." in capsys.readouterr().out
    assert Journal(tmp_path / "events").tail_messages() == [
        {"role": "assistant", "content": "Запам'ятав."},
    ]

    async def recall() -> str:
        book = Book(
            tmp_path / "heare.db",
            profile_dir=tmp_path / "memory",
            journal=Journal(tmp_path / "events"),
        )
        try:
            return await book.recall(UNIQUE)
        finally:
            book.close()

    assert UNIQUE not in asyncio.run(recall())


def test_the_cli_forget_cleans_profile_dir_from_root(tmp_path, monkeypatch):
    monkeypatch.setattr(search, "NOT_YET_A_MEMORY_S", 0.0)
    ids = _seed(tmp_path)
    profile_dir = tmp_path / "custom-profile"
    profile = Profile(profile_dir)
    profile.write("user", f"Мій {UNIQUE} — синій.\nЛюблю гори.")

    code = main([
        "--root", str(profile_dir),
        "forget", ids[0],
        "--db", str(tmp_path / "heare.db"),
        "--events", str(tmp_path / "events"),
    ])

    assert code == 0
    user_block = Profile(profile_dir).blocks["user"]
    assert UNIQUE not in user_block
    assert "Люблю гори." in user_block


async def test_forget_removes_derived_facts_from_the_prompt(tmp_path):
    journal = Journal(tmp_path / "events")
    facts = SQLiteFacts(tmp_path / "heare.db")
    book = Book(
        tmp_path / "heare.db",
        profile_dir=tmp_path / "memory",
        journal=journal,
        facts=facts,
    )
    try:
        await book.keep("user", "Мій улюблений напій — кава.", "text")
        await book.keep("assistant", "Ти любиш каву.", "text")
        heard = next(
            event for event in journal.events() if event.get("kind") == "heard"
        )
        now = time.time()
        facts.add(Fact(
            subject="owner",
            predicate="prefers",
            value="кава",
            text="Your favourite drink is coffee.",
            source="tool",
            trust=USER_SAID,
            status=CONFIRMED,
            confidence=0.9,
            valid_from=now,
            created_at=now,
            source_ids=(heard["id"],),
        ))
        assert "Your favourite drink is coffee." in await book.always()

        await book.forget([heard["id"]])

        assert "coffee" not in (await book.always()).casefold()
        assert facts.current() == []
    finally:
        book.close()


async def test_forgetting_one_line_keeps_a_fact_learned_elsewhere(tmp_path):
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
        await book.keep("user", "Я дуже люблю каву.", "text")
        heard = [
            event for event in journal.events() if event.get("kind") == "heard"
        ]
        now = time.time()
        facts.add(Fact(
            subject="owner",
            predicate="prefers",
            value="каву",
            text="You like coffee.",
            source="tool",
            trust=USER_SAID,
            status=CONFIRMED,
            confidence=0.9,
            valid_from=now,
            created_at=now,
        ))
        fact = facts.current()[0]
        assert fact.id is not None
        assert "You like coffee." in await book.always()

        await book.forget([heard[0]["id"]])

        assert [current.value for current in facts.current()] == ["каву"]
        assert "You like coffee." in await book.always()
    finally:
        book.close()
