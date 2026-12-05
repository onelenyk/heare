"""Which hands get a piece of work: a rule, not a model.

The rule is short:

1. hands the person named go there, and nowhere else when they are away;
2. work that goes on from the last goes to the hands that did the last;
3. otherwise the hands on the machine the person spoke on;
4. otherwise the first hands there are.

The task is the person's words and the last turns of the talk — what the
dispatcher's model used to write out, without the model.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from heare.core import Executor, Task
from heare.core.i18n import _
from heare.reactive.tools.dispatch import Dispatcher, VerifyVerdict


def with_talk(request: str, history: list[dict]) -> str:
    talk = "\n".join(f"{m['role']}: {m['content']}" for m in history if m.get("content"))
    return f"{request}\n\nThe last lines of the talk:\n{talk}" if talk else request


def choose(hands: Iterable[Executor]) -> Executor | None:
    """Lowest id: the answer is the same every time."""
    return min(hands, key=lambda e: e.id, default=None)


class Router(Dispatcher):
    """Assigns by the rule; cutting a long result down is still the model's."""

    def __init__(self, settings: Any, tasks: Callable[[], dict[int, Task]],
                 expected: Callable[[], bool] = lambda: False,
                 present: Callable[[], list[Executor]] = list,
                 context: Callable[[], str] | None = None,
                 ask_llm: Callable[[str, str], Awaitable[str]] | None = None,
                 verify_fn: Callable[[Task], Awaitable[VerifyVerdict]] | None = None,
                 retry_fn: Callable[[Task, str], None] | None = None) -> None:
        super().__init__(settings, ask_llm=ask_llm, verify_fn=verify_fn, retry_fn=retry_fn)
        self._tasks = tasks
        self._expected = expected
        self._present = present
        self._context = context

    async def assign(
        self, request: str, history: list[dict], executors: list[Executor]
    ) -> tuple[str, str]:
        task = with_talk(request, history)
        if self._context is not None:
            extra = self._context().strip()
            if extra:
                task = f"{task}\n\n{extra}"
        tasks = list(self._tasks().values())
        ids = [e.id for e in executors]
        # The one being assigned is the newest with nobody on it yet.
        current = next((t for t in reversed(tasks) if not t.executor), None)
        if current is not None and current.hand:
            chosen = next((e for e in executors if e.id == current.hand), None)
            if chosen is None:
                chosen = choose(e for e in executors if e.machine == current.hand)
            if chosen is None:
                raise RuntimeError(
                    _("The hands on {where} are not connected.").format(
                        where=current.hand))
            return chosen.id, task
        if current is not None and current.follows:
            last = next((t for t in reversed(tasks) if t.executor in ids), None)
            if last is not None:
                return last.executor, task
        if current is not None and current.origin:
            chosen = choose(e for e in executors if e.machine == current.origin)
            if chosen is not None:
                return chosen.id, task
        chosen = choose(executors)
        if chosen is not None:
            return chosen.id, task
        raise RuntimeError(_("No hands are here."))


def executor(id: str, name: str, about: str, machine: str,
             make: Callable[[str, str, str, str], Any],
             others: Callable[[], list[Executor]] = list,
             tasks: Callable[[], dict[int, Task]] = dict) -> Any:
    """The executor for a body that knocked."""
    return make(id, name, about, machine)
