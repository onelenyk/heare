"""Tests for the native multi-agent cognitive core (`mind/`, `board.jsonl`, `deliberate`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from sasori.runtime.native_team import (
    MindStore,
    ProactivityGuard,
    TeamCore,
    Vote,
    deliberate,
)


def test_mind_store_ownership_and_board_inbox(tmp_path: Path) -> None:
    mind = MindStore(tmp_path / "mind")

    # Self owns self.md, cannot write person.md
    ok, _ = mind.write_file("self", "self.md", "# Хто я\n- Живий і чесний.")
    assert ok is True
    denied, msg = mind.write_file("self", "person.md", "hacked")
    assert denied is False
    assert "Denied" in msg

    # Board @mention routing + mark_read
    mind.post_board("critic", "@master", "Тести падають на X", refs=["world.md#errors"])
    mind.post_board("master", "@worker", "Пофікси X")

    master_inbox = mind.read_inbox("master")
    assert len(master_inbox) == 1
    assert master_inbox[0]["from"] == "critic"
    assert master_inbox[0]["refs"] == ["world.md#errors"]
    # Already marked read -> second drain is empty
    assert mind.read_inbox("master") == []

    worker_inbox = mind.read_inbox("worker")
    assert len(worker_inbox) == 1
    assert worker_inbox[0]["text"] == "Пофікси X"


@pytest.mark.asyncio
async def test_deliberate_blind_voting_respects_veto_and_approval() -> None:
    options = {
        "A": "Почистити код і додати тести",
        "B": "Швидкий хак без тестів",
        "C": "Уточнити пріоритет у людини",
    }

    async def _self(_: str) -> Vote:
        return Vote(approved=["A", "B"], favorite="B", why="B швидше")

    async def _rel(_: str) -> Vote:
        return Vote(approved=["A", "C"], favorite="A", why="A надійніше для людини")

    async def _critic(_: str) -> Vote:
        return Vote(approved=["A"], favorite="A", veto="B", why="B зламає продакшн")

    result = await deliberate(
        "Що робимо далі?",
        options,
        voters={"self": _self, "rel": _rel, "critic": _critic},
    )
    assert result.vetoed == ["B"]
    assert result.winner == "A"
    assert "critic->B" in result.veto_reasons


@pytest.mark.asyncio
async def test_deliberate_all_vetoed_returns_none_with_reasons() -> None:
    options = {"A": "Option A", "B": "Option B"}

    async def _v1(_: str) -> Vote:
        return Vote(veto="A", why="Too risky")

    async def _v2(_: str) -> Vote:
        return Vote(veto="B", why="Too slow")

    result = await deliberate("Pick one", options, voters={"v1": _v1, "v2": _v2})
    assert result.winner is None
    assert result.vetoed == ["A", "B"]
    assert len(result.veto_reasons) == 2


def test_proactivity_guard_budget_and_quiet_hours(tmp_path: Path) -> None:
    core = TeamCore(mind=MindStore(tmp_path / "mind"), guard=ProactivityGuard())
    assert core.guard.can_reach_out(hour=14) is True
    assert core.guard.can_reach_out(hour=23) is False
    assert core.guard.can_reach_out(hour=3) is False

    core.guard.record_outreach()
    assert core.guard.can_reach_out(hour=14) is False

    core.guard.record_user_message()
    assert core.guard.can_reach_out(hour=14) is True
