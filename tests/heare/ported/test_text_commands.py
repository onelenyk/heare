"""Reading a turn that is a command to stop, made in code, not by the model."""

from __future__ import annotations

import pytest

from heare.reactive.agent.language.uk import is_halt

NAMES = frozenset({"дока", "доко", "докер"})


@pytest.mark.parametrize(
    ("turn", "halt"),
    [
        ("Дока, стоп", True),
        ("стоп", True),
        ("зупинись, зупинись", True),
        ("Докер, скасуй", True),
        # Into silence «ні» answers a question; «тихо» is about the voice.
        ("ні", False),
        ("тихо", False),
        # A request that happens to start with the word is not the word.
        ("Дока, стоп відтворення музики", False),
        ("", False),
    ],
)
def test_a_stop_is_the_whole_turn(turn: str, halt: bool) -> None:
    assert is_halt(turn, NAMES) is halt
