"""A model in the form the core asks for, backed by ``AgentLoop``.

The provider, the model and the key are looked up on every reply, so a
change in settings is heard on the next turn without a restart.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable

import httpx

from heare.core.forms import Tools
from heare.reactive.agent.background_review import BackgroundReviewCoordinator
from heare.reactive.agent.llm import provider_chain
from heare.reactive.agent.loop import AgentLoop
from heare.reactive.agent.review_signals import (
    background_review_enabled as is_background_review_enabled,
    memory_review_due,
    skill_review_due,
)
from heare.reactive.agent.ttsr import DEFAULT_RULES, StreamGuard, StreamRule

logger = logging.getLogger("heare.reactive.agent")


class Chat:
    def __init__(
        self,
        settings: Any,
        *,
        provider: str | None = None,
        tools: Tools | None = None,
        checkpoint_db: Path | None = None,
        session_id: str = "default",
        pinned_invariants: list[str] | tuple[str, ...] = (),
        on_verb: Callable[[str, dict[str, Any], str], None] | None = None,
        on_verb_result: Callable[[str, dict[str, Any], bool, float, str, str], None] | None = None,
        approval_gate: Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str]]] | None = None,
        stream_rules: tuple[StreamRule, ...] = DEFAULT_RULES,
        memory_nudge_interval: int = 10,
        skill_nudge_interval: int = 10,
        skip_background_review: bool = False,
        background_review_enabled: bool = True,
        review_context_factory: Callable[[], AbstractContextManager[Any]] | None = None,
    ) -> None:
        """provider: pin this place to one provider; None follows settings."""
        self._settings = settings
        self._provider = provider
        self._session_id = session_id
        self._session_epoch = 0
        self._handoff_summary = ""
        self._pinned_invariants = list(pinned_invariants)
        self._stream_rules = tuple(stream_rules)
        self._pending_interrupt: dict[str, Any] | None = None
        self._last_channel: str = ""
        self._turns_since_memory: int = 0
        self._iters_since_skill: int = 0
        self.memory_nudge_interval: int = memory_nudge_interval
        self.skill_nudge_interval: int = skill_nudge_interval
        self.skip_background_review: bool = skip_background_review
        self.background_review_enabled: bool = background_review_enabled
        self.review_context_factory = review_context_factory
        self._review_coordinator = BackgroundReviewCoordinator()
        tokens = int(getattr(settings, "context_tokens", 0) or 0)
        self._runtime = AgentLoop(
            settings,
            provider=provider,
            tools=tools,
            checkpoint_db=checkpoint_db,
            on_verb=on_verb,
            on_verb_result=on_verb_result,
            approval_gate=approval_gate,
            context_chars=max(16_000, tokens * 4) if tokens else 48_000,
        )

    @property
    def history(self) -> list[dict[str, str]]:
        """The conversation the loop owns; Core reads and appends through this."""
        return self._runtime.history

    def seed_history(self, messages: list[dict]) -> None:
        kept = [{"role": m["role"], "content": m["content"]} for m in messages
                if isinstance(m, dict) and m.get("role") in {"user", "assistant"}
                and isinstance(m.get("content"), str) and m["content"]]
        self._runtime.history[:] = kept

    def clear_history(self) -> None:
        self._runtime.history.clear()

    @property
    def current_run_id(self) -> str:
        return f"{self._session_id}:{self._session_epoch}"

    @property
    def recovered_runs(self) -> list[dict[str, Any]]:
        """Runs a previous process left mid-flight, marked interrupted."""
        return list(getattr(self._runtime, "_recovered", []))

    def add_stream_rule(self, rule: StreamRule) -> None:
        """Register an additional TTSR stream guardrail."""
        self._stream_rules = (*self._stream_rules, rule)

    def set_session(self, session_id: str) -> None:
        """Switch active session thread id and reset per-session epoch state."""
        clean = (session_id or "default").strip() or "default"
        if clean != self._session_id:
            prefix = f"{self._session_id}:"
            for tid in [k for k in self._runtime._paused if k.startswith(prefix)]:
                self._runtime._paused.pop(tid, None)
            self._session_id = clean
            self._session_epoch = 0
            self._handoff_summary = ""

    def attach_tools(self, tools: Tools) -> None:
        """Bind a ``Tools`` catalog so ``Toolbox`` tools run inside ``AgentLoop``."""
        self._runtime._tools = tools

    @property
    def valid_tool_names(self) -> set[str]:
        """Names of tools currently exposed by the attached ``Toolbox``."""
        tools_ref = getattr(self, "_tools", None) or getattr(self._runtime, "_tools", None)
        if tools_ref is not None and hasattr(tools_ref, "verbs"):
            return set(tools_ref.verbs())
        return set()

    def _on_llm_iteration(self) -> None:
        self._iters_since_skill += 1

    def _on_skill_write(self) -> None:
        self._iters_since_skill = 0

    def _spawn_background_review(
        self,
        *,
        messages_snapshot: list[dict[str, Any]],
        review_memory: bool = False,
        review_skills: bool = False,
        focus: str | None = None,
    ) -> asyncio.Task[None] | None:
        tools_ref = getattr(self, "_tools", None) or getattr(self._runtime, "_tools", None)
        return self._review_coordinator.spawn(
            settings=self._settings,
            messages_snapshot=messages_snapshot,
            tools=tools_ref,
            review_memory=review_memory,
            review_skills=review_skills,
            focus=focus,
            provider=self._provider,
            session_id=self._session_id,
            review_context_factory=self.review_context_factory,
        )

    async def aclose(self) -> None:
        """Release any paused loop state and cancel any active background review."""
        await self._review_coordinator.cancel(reason="session closed")
        self._runtime._paused.clear()

    async def structured(self, messages: list[dict], schema: type[Any]) -> Any:
        """Ask the active model for a structured response validated against ``schema``."""
        schema_json = json.dumps(schema.model_json_schema(), ensure_ascii=False)
        prompt_msgs = [
            *messages,
            {
                "role": "system",
                "content": (
                    "Respond with a single valid JSON object matching this JSON Schema "
                    f"(no markdown, no prose): {schema_json}"
                ),
            },
        ]
        buf: list[str] = []
        async for ev in self.reply(prompt_msgs, [], is_background=True):
            if ev.get("type") == "delta":
                buf.append(str(ev.get("text") or ""))
        raw = "".join(buf).strip()
        try:
            return schema.model_validate_json(raw)
        except Exception:
            start, end = raw.find("{"), raw.rfind("}")
            if start != -1 and end > start:
                return schema.model_validate_json(raw[start : end + 1])
            raise

    async def reply(
        self,
        messages: list[dict],
        verbs: list[dict],
        *,
        channel: str = "",
        is_urgent_voice: bool = False,
        is_background: bool = False,
    ) -> AsyncIterator[dict]:
        """Stream ``delta``, ``tool_call``, ``interrupt``, and ``usage`` events.

        One more try when the connection drops before a single word:
        a dropped socket is not a reason to say «щось пішло не так». Once
        something has been said, a break is a break.
        """
        effective_messages = list(messages)
        self._last_channel = "voice" if is_urgent_voice else channel
        live_review_turn = not is_background and not self.skip_background_review
        if live_review_turn:
            await self._review_coordinator.cancel()
            self._turns_since_memory += 1
        effective_verbs = list(verbs or [])
        tools_ref = getattr(self, "_tools", None) or getattr(self._runtime, "_tools", None)
        if (
            not is_background
            and tools_ref is not None
            and hasattr(tools_ref, "allowed_names")
        ):
            allowed = tools_ref.allowed_names("voice")
            if allowed is not None:
                known = set(tools_ref.verbs()) if hasattr(tools_ref, "verbs") else set()
                effective_verbs = [
                    v
                    for v in effective_verbs
                    if (
                        (tname := str(((v.get("function") or {}).get("name") or ""))) in allowed
                        or tname.startswith("mcp__")
                        or tname not in known
                    )
                ]
        ttsr_retried = False
        retries = max(1, int(getattr(self._settings, "llm_retries", 2) or 2))
        backoff = max(0.0, float(getattr(self._settings, "llm_retry_backoff", 0.25) or 0.0))
        providers = provider_chain(self._settings, self._provider)
        last_exc: Exception | None = None
        for provider_name in providers:
            self._runtime._provider = provider_name
            for attempt in range(1, retries + 1):
                started = False
                guard = StreamGuard(
                    rules=self._stream_rules,
                    channel="voice" if is_urgent_voice else channel,
                )
                correction_rule: StreamRule | None = None
                thread_id = f"{self._session_id}:{self._session_epoch}"
                try:
                    async for ev in self._runtime.run(
                        effective_messages,
                        effective_verbs,
                        thread_id=thread_id,
                        session_id=self._session_id,
                        session_epoch=self._session_epoch,
                        handoff_summary=self._handoff_summary,
                        pinned_invariants=list(self._pinned_invariants),
                        channel=channel,
                        is_urgent_voice=is_urgent_voice,
                        is_background=is_background,
                        guard=guard,
                        ttsr_retried=ttsr_retried,
                        on_iteration=self._on_llm_iteration if not is_background else None,
                        on_skill_write=self._on_skill_write if not is_background else None,
                    ):
                        kind = ev.get("type")
                        if kind == "_ttsr_retry":
                            correction_rule = ev["rule"]
                            break
                        if kind == "_handoff":
                            new_epoch = int(ev.get("session_epoch") or self._session_epoch)
                            if new_epoch > self._session_epoch:
                                self._session_epoch = new_epoch
                                self._handoff_summary = str(ev.get("handoff_summary") or "")
                            continue
                        if kind == "interrupt":
                            self._pending_interrupt = {
                                "thread_id": ev.get("thread_id", thread_id),
                                "payload": ev.get("payload"),
                            }
                        if kind in ("delta", "acted", "interrupt"):
                            started = True
                        yield ev
                    if correction_rule is not None:
                        ttsr_retried = True
                        logger.info(
                            "TTSR rule %r triggered; retrying with inline correction",
                            correction_rule.id,
                        )
                        effective_messages = [
                            *effective_messages,
                            {
                                "role": "system",
                                "content": f"[stream_correction]{correction_rule.correction}[/stream_correction]",
                            },
                        ]
                        continue
                    self._provider = provider_name
                    if live_review_turn and self._pending_interrupt is None:
                        mem_due = memory_review_due(self)
                        sk_due = skill_review_due(self)
                        if mem_due:
                            self._turns_since_memory = 0
                        if sk_due:
                            self._iters_since_skill = 0
                        if (mem_due or sk_due) and is_background_review_enabled(self):
                            self._spawn_background_review(
                                messages_snapshot=effective_messages,
                                review_memory=mem_due,
                                review_skills=sk_due,
                            )
                    return
                except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                    if started:
                        raise
                    last_exc = exc
                    if attempt == retries:
                        logger.warning(
                            "provider %s failed after %s attempts: %s",
                            provider_name, retries, exc,
                        )
                        break
                    delay = backoff * (2 ** (attempt - 1))
                    logger.warning(
                        "model connection failed (%s) — retry %s/%s in %.2fs",
                        exc, attempt, retries, delay,
                    )
                    if delay:
                        await asyncio.sleep(delay)
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("no model provider could answer")

    async def resume(
        self, answer: Any, *, thread_id: str | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """Resume a paused ``AgentLoop`` run after an approval ``interrupt``."""
        target_thread = thread_id or (
            (self._pending_interrupt or {}).get("thread_id")
            or f"{self._session_id}:{self._session_epoch}"
        )
        self._pending_interrupt = None
        async for ev in self._runtime.resume(
            answer, thread_id=target_thread, guard=None
        ):
            kind = ev.get("type")
            if kind == "_ttsr_retry":
                continue
            if kind == "_handoff":
                new_epoch = int(ev.get("session_epoch") or self._session_epoch)
                if new_epoch > self._session_epoch:
                    self._session_epoch = new_epoch
                    self._handoff_summary = str(ev.get("handoff_summary") or "")
                continue
            if kind == "interrupt":
                self._pending_interrupt = {
                    "thread_id": ev.get("thread_id", target_thread),
                    "payload": ev.get("payload"),
                }
            yield ev
