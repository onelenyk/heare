"""The self-learning cadence a turn ended on, for background review scheduling.

Runs background memory/skill review on two counters: user turns since the last
memory review (``memory_nudge_interval``) and tool-calling iterations since the
last skill review (``skill_nudge_interval``).
"""

from __future__ import annotations

from typing import Any, NoReturn


def _read_only(*_args: Any, **_kwargs: Any) -> NoReturn:
    raise TypeError("review_signals is read-only")


class ReviewSignals(dict):
    """A read-only ``dict`` so callbacks/observers cannot mutate shared cadence state."""

    __setitem__ = __delitem__ = __ior__ = _read_only  # type: ignore[assignment]
    clear = pop = popitem = setdefault = update = _read_only  # type: ignore[assignment]

    def __reduce__(self) -> tuple[type[ReviewSignals], tuple[dict[str, Any]]]:
        return (ReviewSignals, (dict(self),))


def _available_tool_names(agent: Any) -> set[str]:
    valid = getattr(agent, "valid_tool_names", None)
    if valid is not None:
        return set(valid)
    tools = getattr(agent, "_tools", None) or getattr(
        getattr(agent, "_runtime", None), "_tools", None
    )
    if tools is not None and hasattr(tools, "verbs"):
        return set(tools.verbs())
    return set()


def _nudge_interval(agent: Any, public_attr: str, private_attr: str) -> int:
    val = getattr(agent, public_attr, None)
    if val is None:
        val = getattr(agent, private_attr, 0)
    return int(val or 0)


def skill_review_due(agent: Any) -> bool:
    """Whether enough tool-calling iterations have passed and the ``skills`` tool is available."""
    interval = _nudge_interval(agent, "skill_nudge_interval", "_skill_nudge_interval")
    iters = int(getattr(agent, "_iters_since_skill", 0) or 0)
    return interval > 0 and iters >= interval and "skills" in _available_tool_names(agent)


def memory_review_due(agent: Any) -> bool:
    """Whether enough user turns have passed and the ``memory`` tool is available."""
    interval = _nudge_interval(agent, "memory_nudge_interval", "_memory_nudge_interval")
    turns = int(getattr(agent, "_turns_since_memory", 0) or 0)
    return interval > 0 and turns >= interval and "memory" in _available_tool_names(agent)


def background_review_enabled(agent: Any) -> bool:
    """Whether an automatic post-turn review is enabled for *agent*."""
    if getattr(agent, "skip_background_review", False) or getattr(agent, "_delegate_depth", 0) > 0:
        return False
    return bool(getattr(agent, "background_review_enabled", True))


def build_review_signals(
    agent: Any, *, memory_review_due: bool, skill_review_due: bool
) -> ReviewSignals:
    """Build a read-only ``ReviewSignals`` snapshot for the current turn."""
    return ReviewSignals(
        tool_iterations_since_skill_review=int(getattr(agent, "_iters_since_skill", 0) or 0),
        user_turns_since_memory_review=int(getattr(agent, "_turns_since_memory", 0) or 0),
        skill_review_due=bool(skill_review_due),
        memory_review_due=bool(memory_review_due),
        background_review_enabled=background_review_enabled(agent),
        skill_nudge_interval=_nudge_interval(
            agent, "skill_nudge_interval", "_skill_nudge_interval"
        ),
        memory_nudge_interval=_nudge_interval(
            agent, "memory_nudge_interval", "_memory_nudge_interval"
        ),
    )
