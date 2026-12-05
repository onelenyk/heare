"""The router: which hands get the work, by a rule and not a model."""

from __future__ import annotations

import pytest

from heare.core.forms import Task
from heare.core.i18n import _ as said
from heare.reactive.tools.route import Router


class Named:
    def __init__(self, name, does=None, machine="", id=""):
        self.name, self.about, self.does = name, "", does
        self.id, self.machine = id or name, machine
        self.tasks: list[str] = []

    async def run(self, task, desk):
        self.tasks.append(task)
        if self.does is not None:
            return self.does(task)
        return f"{self.name}: готово"


def _router(*tasks: Task) -> Router:
    return Router(None, lambda: {t.id: t for t in tasks})


async def test_first_executor_by_id_wins():
    router = _router(Task(1, "x", ""))
    assert (await router.assign("x", [], [Named("opencode")]))[0] == "opencode"


async def test_work_that_goes_on_goes_to_the_hands_that_did_the_last():
    router = _router(Task(1, "напиши тест", "opencode", status="done"),
                     Task(2, "а тепер запусти", "", follows=True))
    assert (await router.assign("а тепер запусти", [],
                                [Named("other"), Named("opencode")]))[0] == "opencode"


async def test_the_task_carries_the_last_turns_of_the_talk():
    router = _router(Task(1, "x", ""))
    _name, task = await router.assign("видали його", [
        {"role": "user", "content": "створи файл a.txt"},
        {"role": "assistant", "content": "Створив."}], [Named("opencode")])
    assert task.startswith("видали його") and "створи файл a.txt" in task


async def test_an_explicit_hand_wins():
    router = _router(Task(1, "x", "", hand="cli@mac"))
    assert (await router.assign("x", [], [
        Named("cli", id="cli@server", machine="server"),
        Named("cli", id="cli@mac", machine="mac"),
    ]))[0] == "cli@mac"


async def test_same_machine_origin_wins():
    router = _router(Task(1, "x", "", origin="mac"))
    assert (await router.assign("x", [], [
        Named("cli", id="cli@server", machine="server"),
        Named("cli", id="cli@mac", machine="mac"),
    ]))[0] == "cli@mac"


async def test_missing_explicit_hand_raises():
    router = _router(Task(1, "x", "", hand="missing"))
    with pytest.raises(RuntimeError, match=said("The hands on {where} are not connected.").format(where="missing")):
        await router.assign("x", [], [Named("opencode")])
