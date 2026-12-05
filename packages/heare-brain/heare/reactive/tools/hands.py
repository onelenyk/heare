"""Commanding the hands: choosing, delegating, planning, continuing, undoing.

An order goes to a connected hand (``heare-cli-hands`` or ``heare-native-hands``)
without blocking the conversation.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from heare.core.forms import Task
from heare.core.i18n import _
from heare.core.state import State

# What the brain knows of a hand: its id, its channel, its machine, its line.
Hand = tuple[str, str, str, str]


def choose(hands: list[Hand], wanted: str) -> tuple[str, str]:
    """The hand's id, or ('', why not) when there is no single answer."""
    if not hands:
        return "", _("No hands are connected now.")
    wanted = wanted.strip()
    if wanted:
        if any(pid == wanted for pid, *_rest in hands):
            return wanted, ""
        return "", _("No such hands: {hand}.").format(hand=wanted)
    if len(hands) != 1:
        listing = ", ".join(f"{about} ({pid})" for pid, _name, _machine, about in hands)
        return "", _("Which hands? {hands}.").format(hands=listing)
    return hands[0][0], ""


def same_task(state: State, words: Any, request: str, hand: str = "") -> Task | None:
    """A piece of work already running that this request repeats."""
    asked = set(words.tokens(request))
    for task in state.tasks.values():
        if task.status != "running" or task.hand != hand:
            continue
        running = set(words.tokens(task.request))
        common = len(asked & running)
        if common and common >= 0.5 * min(len(asked), len(running)):
            return task
    return None


async def delegate(
    start: Callable[[str, bool, str], Task],
    state: State,
    words: Any,
    arguments: dict,
    *,
    await_task: Callable[[int, float], Awaitable[Task | None]] | None = None,
    inline_wait_s: float = 0.0,
) -> str:
    """Hand work to an executor; return inline if it finishes within ``inline_wait_s``."""
    request = str(arguments.get("task", "")).strip()
    if not request:
        return "Nothing was started: the task was empty."
    hand = str(arguments.get("hand") or "").strip()
    if same_task(state, words, request, hand) is not None:
        return "That is already under way."
    task = start(request, arguments.get("continues") is True, hand)
    if await_task is not None and inline_wait_s > 0:
        finished = await await_task(task.id, inline_wait_s)
        if finished is not None:
            return f"Completed ({finished.status}): {finished.result}"
    return "Handed over: the work has started."


async def plan(
    start: Callable[[str, str], Task],
    hands: list[Hand],
    arguments: dict,
) -> str:
    """Ask the hands for a plan without changing anything on disk."""
    request = str(arguments.get("task") or "").strip()
    if not request:
        return _("Nothing to plan: the task was empty.")
    hand, why_not = choose(hands, str(arguments.get("hand") or ""))
    if not hand:
        return why_not
    start(request, hand)
    return _("Asked the hands for a plan.")


async def recent(
    start: Callable[[str], Task],
    hands: list[Hand],
    arguments: dict,
) -> str:
    """Ask the hands what they did lately. The list arrives as a message."""
    hand, why_not = choose(hands, str(arguments.get("hand") or ""))
    if not hand:
        return why_not
    start(hand)
    return _("Asked the hands what they did lately.")


async def continuing(
    start: Callable[[str, str, str, bool], Task],
    hands: list[Hand],
    arguments: dict,
) -> str:
    """Go on with (or fork) a named session on the hands."""
    request = str(arguments.get("task") or "").strip()
    if not request:
        return _("Nothing to do: the task was empty.")
    session = str(arguments.get("session") or "").strip()
    if not session:
        return _("Which piece of work? Ask what the hands did lately first.")
    hand, why_not = choose(hands, str(arguments.get("hand") or ""))
    if not hand:
        return why_not
    start(request, session, hand, arguments.get("fork") is True)
    return _("Asked the hands to go on with it.")


async def undo(
    start: Callable[[str], Task],
    hands: list[Hand],
    arguments: dict,
) -> str:
    """Order the hands to put back what the last piece of work changed."""
    hand, why_not = choose(hands, str(arguments.get("hand") or ""))
    if not hand:
        return why_not
    start(hand)
    return _("Asked the hands to put it back.")
