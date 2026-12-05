"""The model that hands work out: who does it, what exactly, what came of it.

The model that talks only decides that something is a job. Everything
about the job is decided here, in the background, after the person has
already heard «Беру.» — so none of it slows the conversation down.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from pydantic import BaseModel

from heare.core import Executor, Task

logger = logging.getLogger("heare.delegate")

MAX_VERIFY_RETRIES = 2
FEEDBACK_MARKER = "\n\n[Verification feedback]:"


def root_request(request: str) -> str:
    """Return the original user request before any verification feedback suffix."""
    return request.split(FEEDBACK_MARKER, 1)[0]


class VerifyVerdict(BaseModel):
    """Structured verification result for completed hand work."""

    verdict: Literal["accept", "retry_with_feedback", "ask_user"] = "accept"
    feedback: str = ""
    question: str = ""

# Longer than this is not something to say aloud; it gets cut to the point.
SPEAKABLE_CHARS = 280

_ASSIGN = (
    "You hand out work. A person asked the assistant for something in a talk. "
    "Write the task for an executor so that it is clear without the talk: "
    "what exactly to do and what to give back. Take from the talk all that "
    "makes the request precise (which file, project or thing it is about). "
    "Make nothing up. The executor answers briefly, to the point, in the "
    "language the person spoke.\n\n"
    "The first line of the answer is only the executor's name from the list. "
    "Then the task."
)
_BRIEF = (
    "Here is an executor's result. Cut it to one to three sentences that can "
    "be said aloud, in the language the person spoke: what came of it and "
    "the most important details — numbers, names, what failed. No markup, "
    "lists or code. Add nothing of your own."
)


class Dispatcher:
    def __init__(
        self,
        settings: Any,
        ask_llm: Callable[[str, str], Awaitable[str]] | None = None,
        verify_fn: Callable[[Task], Awaitable[VerifyVerdict]] | None = None,
        retry_fn: Callable[[Task, str], None] | None = None,
    ) -> None:
        self._settings = settings
        self._ask_llm = ask_llm
        self._verify_fn = verify_fn
        self._retry_fn = retry_fn
        self._retries_by_root: dict[str, int] = {}

    async def ask(self, system: str, user: str) -> str:
        if self._ask_llm is None:
            raise RuntimeError("Dispatcher has no ask_llm configured")
        return await self._ask_llm(system, user)

    async def assign(
        self, request: str, history: list[dict], executors: list[Executor]
    ) -> tuple[str, str]:
        names = [e.name for e in executors]
        if len(names) == 1 and not history:
            return names[0], request
        roster = "\n".join(f"- {e.name}: {e.about}" for e in executors)
        talk = "\n".join(f"{m['role']}: {m['content']}" for m in history)
        try:
            answer = await self.ask(
                _ASSIGN,
                f"Executors:\n{roster}\n\nThe talk:\n{talk}\n\nRequest: {request}",
            )
        except Exception:
            logger.exception("could not write the task — handing the request over as said")
            return names[0], request
        first, _, rest = answer.partition("\n")
        chosen = next((n for n in names if n in first.lower()), None)
        if chosen is None:
            # It skipped the name: the whole answer is the task.
            return names[0], answer or request
        return chosen, rest.strip() or request

    async def brief(self, task: Task) -> str:
        if (
            self._verify_fn is not None
            and task.status == "done"
            and task.executor
            and not task.verb
            and not getattr(task, "_inline_consumed", False)
        ):
            root_key = root_request(task.request)
            retries = self._retries_by_root.get(root_key, 0)
            try:
                verdict = await self._verify_fn(task)
            except Exception:
                logger.exception("task verification failed — falling back to brief")
                verdict = VerifyVerdict(verdict="accept")
            if (
                verdict.verdict == "retry_with_feedback"
                and retries < MAX_VERIFY_RETRIES
                and self._retry_fn is not None
                and verdict.feedback.strip()
            ):
                if len(self._retries_by_root) >= 200:
                    self._retries_by_root.clear()
                self._retries_by_root[root_key] = retries + 1
                self._retry_fn(task, verdict.feedback.strip())
                return ""
            self._retries_by_root.pop(root_key, None)
            if verdict.verdict == "ask_user" and verdict.question.strip():
                return verdict.question.strip()

        if len(task.result) <= SPEAKABLE_CHARS:
            return task.result
        try:
            return await self.ask(
                _BRIEF, f"Request: {task.request}\n\nResult:\n{task.result}"
            ) or task.result[:SPEAKABLE_CHARS]
        except Exception:
            logger.exception("could not cut the result down")
            return task.result[:SPEAKABLE_CHARS]
