"""A model in the form the core asks for, backed by the LangGraph orchestrator.

The provider, the model and the key are looked up on every reply, so a
change in settings is heard on the next turn without a restart. LangGraph
and LangChain are imported lazily on the first ``reply()`` call.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable

import httpx

from heare.core.forms import Tools
from heare.reactive.agent.graph_nodes import GraphRuntime
from heare.reactive.agent.llm import resolve_llm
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
        on_verb: Callable[[str, dict[str, Any]], None] | None = None,
        approval_gate: Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str]]] | None = None,
        stream_rules: tuple[StreamRule, ...] = DEFAULT_RULES,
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
        self._runtime = GraphRuntime(
            settings,
            provider=provider,
            tools=tools,
            checkpoint_db=checkpoint_db,
            on_verb=on_verb,
            approval_gate=approval_gate,
        )

    def add_stream_rule(self, rule: StreamRule) -> None:
        """Register an additional TTSR stream guardrail."""
        self._stream_rules = (*self._stream_rules, rule)

    def set_session(self, session_id: str) -> None:
        """Switch active session thread id and reset per-session epoch state."""
        clean = (session_id or "default").strip() or "default"
        if clean != self._session_id:
            self._session_id = clean
            self._session_epoch = 0
            self._handoff_summary = ""

    def attach_tools(self, tools: Tools) -> None:
        """Bind a ``Tools`` catalog so ``Toolbox`` tools run inside the graph."""
        self._runtime._tools = tools

    async def aclose(self) -> None:
        """Close any open checkpoint database connection."""
        await self._runtime.aclose()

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
        """Stream ``delta``, ``tool_call``, and ``usage`` events from LangGraph.

        One more try when the connection drops before a single word:
        a dropped socket is not a reason to say «щось пішло не так». Once
        something has been said, a break is a break.
        """
        effective_messages = list(messages)
        self._last_channel = "voice" if is_urgent_voice else channel
        effective_verbs = list(verbs or [])
        tools_ref = getattr(self, "_tools", None) or getattr(self._runtime, "_tools", None)
        if (is_urgent_voice or channel == "voice") and tools_ref is not None and hasattr(tools_ref, "allowed_names"):
            allowed = tools_ref.allowed_names("voice")
            if allowed is not None:
                effective_verbs = [
                    v for v in effective_verbs
                    if (
                        (tname := str(((v.get("function") or {}).get("name") or ""))) in allowed
                        or tname.startswith("mcp__")
                    )
                ]
        ttsr_retried = False
        for attempt in (1, 2):
            cfg = resolve_llm(self._settings, self._provider)
            started = False
            guard = StreamGuard(
                rules=self._stream_rules,
                channel="voice" if is_urgent_voice else channel,
            )
            correction_rule: StreamRule | None = None
            try:
                graph = await self._runtime.ensure_graph()
                thread_id = f"{self._session_id}:{self._session_epoch}"
                initial_input: dict[str, Any] = {
                    "pinned_invariants": list(self._pinned_invariants),
                    "handoff_summary": self._handoff_summary,
                    "session_id": self._session_id,
                    "session_epoch": self._session_epoch,
                }
                run_config: dict[str, Any] = {
                    "configurable": {
                        "thread_id": thread_id,
                        "raw_messages": effective_messages,
                        "verbs": effective_verbs,
                        "api_style": cfg.api_style,
                        "channel": channel,
                        "is_urgent_voice": is_urgent_voice,
                        "is_background": is_background,
                    }
                }
                async for ev in self._consume_graph_stream(
                    graph, initial_input, run_config, thread_id=thread_id, guard=guard,
                    ttsr_retried=ttsr_retried,
                ):
                    if ev.get("type") == "_ttsr_retry":
                        correction_rule = ev["rule"]
                        break
                    if ev.get("type") == "delta":
                        started = True
                    yield ev
                if correction_rule is not None:
                    ttsr_retried = True
                    logger.info("TTSR rule %r triggered; retrying with inline correction", correction_rule.id)
                    effective_messages = [
                        *effective_messages,
                        {
                            "role": "system",
                            "content": f"[stream_correction]{correction_rule.correction}[/stream_correction]",
                        },
                    ]
                    continue
                return
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                if started or attempt == 2:
                    raise
                logger.warning("model connection failed (%s) — trying once more", exc)

    async def resume(
        self, answer: Any, *, thread_id: str | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """Resume a graph frozen at ``interrupt()`` using ``Command(resume=answer)``."""
        from langgraph.types import Command

        target_thread = thread_id or (
            (self._pending_interrupt or {}).get("thread_id")
            or f"{self._session_id}:{self._session_epoch}"
        )
        self._pending_interrupt = None
        graph = await self._runtime.ensure_graph()
        run_config: dict[str, Any] = {"configurable": {"thread_id": target_thread}}
        guard = StreamGuard(rules=self._stream_rules, channel=self._last_channel)
        async for ev in self._consume_graph_stream(
            graph, Command(resume=answer), run_config, thread_id=target_thread,
            guard=guard, ttsr_retried=True,
        ):
            if ev.get("type") != "_ttsr_retry":
                yield ev

    async def _consume_graph_stream(
        self,
        graph: Any,
        stream_input: Any,
        run_config: dict[str, Any],
        *,
        thread_id: str,
        guard: StreamGuard | None = None,
        ttsr_retried: bool = False,
    ) -> AsyncIterator[dict[str, Any]]:
        started = False
        async for mode, payload in graph.astream(
            stream_input,
            config=run_config,
            stream_mode=["messages", "updates"],
        ):
            if mode == "messages":
                chunk, meta = payload
                if (
                    meta.get("langgraph_node") != "model"
                    or chunk.__class__.__name__ != "AIMessageChunk"
                ):
                    continue
                thinking = (getattr(chunk, "additional_kwargs", None) or {}).get("thinking")
                if isinstance(thinking, str) and thinking:
                    yield {"type": "thinking", "text": thinking}
                content = getattr(chunk, "content", "")
                if isinstance(content, str) and content:
                    if guard is not None:
                        violated = guard.check(content)
                        if violated is not None and not started and not ttsr_retried:
                            yield {"type": "_ttsr_retry", "rule": violated}
                            return
                    started = True
                    yield {"type": "delta", "text": content}
            elif mode == "updates" and isinstance(payload, dict):
                if "__interrupt__" in payload:
                    raw = payload["__interrupt__"]
                    first = raw[0] if isinstance(raw, (list, tuple)) and raw else raw
                    intr_val = getattr(first, "value", first)
                    self._pending_interrupt = {"thread_id": thread_id, "payload": intr_val}
                    yield {"type": "interrupt", "thread_id": thread_id, "payload": intr_val}
                if "model" in payload:
                    usage = (payload["model"] or {}).get("usage") or {}
                    if usage:
                        yield {"type": "usage", **usage}
                if "tools" in payload:
                    if (payload["tools"] or {}).get("acted"):
                        yield {"type": "acted"}
                if "finalize" in payload:
                    fin = payload["finalize"] or {}
                    for call in fin.get("pending_external_calls") or []:
                        yield call
                    new_epoch = int(fin.get("session_epoch") or self._session_epoch)
                    if new_epoch > self._session_epoch:
                        self._session_epoch = new_epoch
                        self._handoff_summary = str(fin.get("handoff_summary") or "")
