"""Non-blocking background worker dispatcher for Master sessions.

Master stays responsive to the person at all times: long work (shell, code,
sub-agents) is dispatched via `WorkerDispatcher.spawn(...)`, runs as an
independent asyncio task, and reports completion back as `LoopVerdict` items
for `MergeGate`.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal
from uuid import uuid4

from sasori.runtime.monitor import LoopVerdict

WorkerStatus = Literal["running", "done", "failed", "cancelled"]
WorkerRunner = Callable[[], Awaitable[tuple[bool, str]]]


@dataclass
class WorkerJob:
    """Mutable live status of one background worker."""

    job_id: str
    goal: str
    reply_expected: bool = True
    based_on_epoch: int = 0
    status: WorkerStatus = "running"
    ok: bool = False
    result: str = ""
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    task: asyncio.Task[None] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class WorkerResult:
    """Immutable completion record ready for MergeGate or [handoff]."""

    job_id: str
    goal: str
    ok: bool
    result: str
    reply_expected: bool
    based_on_epoch: int


class WorkerDispatcher:
    """Tracks and runs non-blocking background worker tasks for a session."""

    def __init__(self) -> None:
        self._jobs: dict[str, WorkerJob] = {}
        self._completed: list[WorkerResult] = []

    def spawn(
        self,
        goal: str,
        runner: WorkerRunner,
        *,
        reply_expected: bool = True,
        based_on_epoch: int = 0,
    ) -> WorkerJob:
        """Start a worker in the background and return its job handle immediately."""
        job_id = f"w_{uuid4().hex[:8]}"
        job = WorkerJob(
            job_id=job_id,
            goal=goal.strip(),
            reply_expected=reply_expected,
            based_on_epoch=based_on_epoch,
        )
        self._jobs[job_id] = job

        async def _run() -> None:
            try:
                ok, output = await runner()
                job.ok = bool(ok)
                job.result = str(output)
                job.status = "done" if job.ok else "failed"
            except asyncio.CancelledError:
                job.ok = False
                job.result = "cancelled"
                job.status = "cancelled"
                raise
            except Exception as exc:
                job.ok = False
                job.result = f"{type(exc).__name__}: {str(exc)[:200]}"
                job.status = "failed"
            finally:
                job.finished_at = time.monotonic()
                if job.status != "cancelled":
                    self._completed.append(
                        WorkerResult(
                            job_id=job.job_id,
                            goal=job.goal,
                            ok=job.ok,
                            result=job.result,
                            reply_expected=job.reply_expected,
                            based_on_epoch=job.based_on_epoch,
                        )
                    )

        job.task = asyncio.create_task(_run())
        return job

    def active_jobs(self) -> list[WorkerJob]:
        """Return currently running jobs (for [handoff] and S_umwelt)."""
        return [j for j in self._jobs.values() if j.status == "running"]

    def get(self, job_id: str) -> WorkerJob | None:
        return self._jobs.get(job_id)

    def drain_completed(self) -> list[WorkerResult]:
        """Pop all completed worker results since the last drain."""
        items = list(self._completed)
        self._completed.clear()
        return items

    def to_verdicts(self, *, current_epoch: int) -> list[LoopVerdict]:
        """Drain completed results and convert them to LoopVerdict items for MergeGate."""
        verdicts: list[LoopVerdict] = []
        for res in self.drain_completed():
            kind = "context" if res.ok else "risk"
            summary = " ".join(res.result.split())[:240] or ("done" if res.ok else "failed")
            verdicts.append(
                LoopVerdict.emit(
                    origin=f"worker:{res.job_id}",
                    kind=kind,
                    text=f"goal={res.goal[:80]}; ok={res.ok}; result={summary}",
                    based_on_epoch=current_epoch,
                )
            )
        return verdicts

    async def cancel(self, job_id: str) -> bool:
        """Cancel a running worker by id."""
        job = self._jobs.get(job_id)
        if job is None or job.task is None or job.task.done():
            return False
        job.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await job.task
        return True

    async def cancel_all(self) -> None:
        """Cancel all running workers (used on session reset/shutdown)."""
        tasks = [
            j.task for j in self._jobs.values() if j.task is not None and not j.task.done()
        ]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._completed.clear()
