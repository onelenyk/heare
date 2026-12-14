"""Isolated sub-agent delegation for foreground ``delegate_task`` calls.

Spawns one-shot ``AgentLoop`` workers (1 to 3 tasks, synchronous or background)
scoped to a ``DelegateProfile`` toolset that excludes ``delegate_task`` itself,
guaranteeing single-level delegation with no recursion.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from heare.reactive.agent.llm import resolve_llm, role_llm
from heare.reactive.agent.loop import AgentLoop
from heare.reactive.agent.run_store import Run, RunStore

logger = logging.getLogger("heare.reactive.agent.delegate")

MAX_DELEGATE_TASKS = 3


@dataclass(frozen=True, slots=True)
class DelegateProfile:
    """Configuration profile for a delegated sub-agent run."""

    name: str
    toolset: str
    system_prompt: str
    max_steps: int = 16
    role_model_key: str = ""


DEFAULT_PROFILES: dict[str, DelegateProfile] = {
    "work": DelegateProfile(
        name="work",
        toolset="work",
        max_steps=20,
        system_prompt=(
            "You are a focused worker sub-agent executing a delegated task. "
            "Complete the task thoroughly using your tools, verify your changes "
            "when applicable, and return a clear summary covering: files changed, "
            "commands or tests run with their outcomes, and any commits created."
        ),
    ),
    "research": DelegateProfile(
        name="research",
        toolset="research",
        max_steps=8,
        system_prompt=(
            "You are a read-only research sub-agent. Inspect the codebase, "
            "search files, or review context with your read-only tools and return "
            "concise factual findings backed by concrete evidence (file paths, "
            "symbols, and observed outputs)."
        ),
    ),
}


class Delegator:
    """Spawn and manage isolated 1-level delegated ``AgentLoop`` tasks."""

    def __init__(
        self,
        settings: Any,
        toolbox: Any,
        *,
        store: Callable[[], RunStore] | None = None,
        parent_run_id: Callable[[], str] = lambda: "",
        session_id: Callable[[], str] = lambda: "default",
        approval_gate: Any = None,
        announce: Callable[[str, str], Awaitable[None]] | None = None,
        profiles: dict[str, DelegateProfile] | None = None,
    ) -> None:
        self._settings = settings
        self._toolbox = toolbox
        self._store = store
        self._parent_run_id = parent_run_id
        self._session_id = session_id
        self._approval_gate = approval_gate
        self._announce = announce
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._profiles: dict[str, DelegateProfile] = dict(
            DEFAULT_PROFILES if profiles is None else profiles
        )
        self._seq = 0

    def register_profile(self, profile: DelegateProfile) -> None:
        """Register or replace a delegation profile."""
        self._profiles[profile.name] = profile

    def _next_id(self, profile_name: str) -> str:
        self._seq += 1
        return f"del-{profile_name}-{time.time_ns()}-{self._seq}"

    async def _execute_single(
        self,
        task_text: str,
        prof: DelegateProfile,
        rid: str,
    ) -> str:
        role_key = prof.role_model_key or prof.name
        provider, model = role_llm(self._settings, role_key)
        cost_cap = float(getattr(self._settings, f"{role_key}_cost_cap", 0.0) or 0.0)
        try:
            cfg = resolve_llm(self._settings, provider, model)
            identity: dict[str, Any] = {"provider": cfg.provider, "model": cfg.model}
        except RuntimeError:
            identity = {
                k: v for k, v in (("provider", provider), ("model", model)) if v
            }

        store = self._store() if self._store is not None else None
        if store is not None:
            store.start(
                Run(
                    run_id=rid,
                    role=prof.name,
                    parent_run_id=self._parent_run_id(),
                    workspace=prof.toolset,
                    executor="native",
                    model_identity=identity,
                )
            )

        buf: list[str] = []
        last_text = ""

        def _clear_narration(*_args: Any) -> None:
            nonlocal last_text
            if buf:
                last_text = "".join(buf).strip() or last_text
                buf.clear()

        toolbox = self._toolbox.view() if hasattr(self._toolbox, "view") else self._toolbox
        worker = AgentLoop(
            self._settings,
            provider=provider,
            model=model,
            max_cost=cost_cap,
            tools=toolbox,
            on_verb=_clear_narration,
            approval_gate=self._approval_gate,
            max_tool_steps=prof.max_steps,
            max_work_steps=prof.max_steps,
        )
        verbs = [
            schema
            for schema, _fn in toolbox.verbs(toolset=prof.toolset).values()
        ]
        messages = [
            {"role": "system", "content": prof.system_prompt},
            {"role": "user", "content": task_text},
        ]

        status = "done"
        interrupted = False
        try:
            async for ev in worker.run(
                messages,
                verbs,
                thread_id=f"delegate:{prof.name}:{rid}",
                session_id=self._session_id(),
                session_epoch=0,
                handoff_summary="",
                pinned_invariants=[],
                toolset=prof.toolset,
                is_background=True,
            ):
                kind = ev.get("type")
                if kind == "interrupt":
                    status = "stopped"
                    interrupted = True
                    break
                if kind == "tool_call":
                    _clear_narration()
                elif kind == "delta":
                    buf.append(str(ev.get("text") or ""))
        except asyncio.CancelledError:
            status = "stopped"
            raise
        except Exception:
            status = "failed"
            raise
        finally:
            text = "".join(buf).strip() or last_text
            if store is not None:
                store.finish(rid, status, {"summary": text})

        if interrupted:
            if text:
                return f"{text}\nStopped: tool approval was declined or interrupted."
            return "Stopped: tool approval was declined or interrupted."
        return text or "(completed with no output)"

    async def _run_batch(
        self,
        tasks: list[str],
        prof: DelegateProfile,
        base_rid: str,
    ) -> str:
        if len(tasks) == 1:
            return await self._execute_single(tasks[0], prof, base_rid)
        rids = [f"{base_rid}-{idx}" for idx in range(1, len(tasks) + 1)]
        results = await asyncio.gather(
            *(self._execute_single(t, prof, rid) for t, rid in zip(tasks, rids))
        )
        return "\n\n".join(
            f"### Task {idx}: {task}\n{res}"
            for idx, (task, res) in enumerate(zip(tasks, results), 1)
        )

    async def run(
        self,
        tasks: list[str],
        *,
        profile: str = "work",
        background: bool = False,
    ) -> str:
        """Validate and run 1-3 isolated tasks synchronously or in the background."""
        prof = self._profiles.get(profile)
        if prof is None:
            known = ", ".join(sorted(self._profiles)) or "(none)"
            raise ValueError(
                f"Unknown delegate profile {profile!r}; expected one of: {known}"
            )
        if not isinstance(tasks, (list, tuple)):
            raise ValueError(
                f"tasks must be a list of 1 to {MAX_DELEGATE_TASKS} non-empty strings."
            )
        cleaned = [t.strip() for t in tasks if isinstance(t, str) and t.strip()]
        if len(cleaned) != len(tasks) or not (1 <= len(cleaned) <= MAX_DELEGATE_TASKS):
            raise ValueError(
                f"tasks must contain 1 to {MAX_DELEGATE_TASKS} non-empty strings."
            )

        rid = self._next_id(prof.name)
        if not background:
            return await self._run_batch(cleaned, prof, rid)

        async def _bg() -> None:
            try:
                summary = await self._run_batch(cleaned, prof, rid)
                if self._announce is not None:
                    await self._announce(profile, summary)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("background delegate task %s failed", rid)
                if self._announce is not None:
                    await self._announce(
                        profile,
                        f"Background {profile} task ({rid}) failed: {exc}",
                    )
            finally:
                self._tasks.pop(rid, None)

        task = asyncio.create_task(_bg(), name=f"delegate:{rid}")
        self._tasks[rid] = task
        return f"Started background {profile} task ({rid}). I will report back when it finishes."

    async def stop_all(self) -> int:
        """Cancel and await all active background delegation tasks."""
        tasks = list(self._tasks.values())
        if not tasks:
            return 0
        cancelled = 0
        for task in tasks:
            if not task.done():
                task.cancel()
                cancelled += 1
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        return cancelled
