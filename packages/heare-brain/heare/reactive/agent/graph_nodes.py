"""Four-node LangGraph orchestrator for ``heare.reactive.agent``.

Topology:
    START -> prepare -> model -> (tools -> model | finalize) -> END

All ``langchain_core`` and ``langgraph`` imports are deferred until the first
graph build so module import stays instant for ``/health`` and core gating.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import AsyncExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable, Callable

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig

from heare.core.forms import Tools
from heare.reactive.agent.graph_state import (
    NudgeTracker,
    _detect_repeating_cycle,
    build_handoff_summary,
    canonical_tool_args,
    compact_messages,
    get_graph_state_type,
    split_system_context,
)
from heare.reactive.agent.llm import LLMConfig, resolve_llm, stream_chat_events

logger = logging.getLogger("heare.reactive.agent.graph")

_DEFAULT_MAX_KEEP = 16
_DEFAULT_HANDOFF_MESSAGES = 36
_DEFAULT_HANDOFF_CHARS = 24_000
_DEFAULT_MAX_TOOL_STEPS = 12


def _is_approved(decision: Any) -> bool:
    """Interpret a human-in-the-loop resume decision across voice/text channels."""
    if isinstance(decision, bool):
        return decision
    if isinstance(decision, dict):
        if "approved" in decision:
            return bool(decision["approved"])
        if "allow" in decision:
            return bool(decision["allow"])
    text = str(decision or "").strip()
    if text.lower() in {"yes", "y", "ok", "true", "allow", "approve"}:
        return True
    from heare.reactive.agent.language import en, uk

    return bool(uk.consent(text) or en.consent(text))


def _parse_tool_args(raw: object) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return {}
        try:
            parsed = json.loads(stripped)
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        except json.JSONDecodeError:
            return {"raw": raw}
    return {}


def _lc_to_wire_messages(messages: list[Any]) -> list[dict[str, Any]]:
    """Convert LangChain messages back into ``llm.stream_chat_events`` dicts."""
    wire: list[dict[str, Any]] = []
    for msg in messages:
        role = getattr(msg, "type", "")
        content = getattr(msg, "content", "")
        if isinstance(content, list):
            content = "".join(
                str(block.get("text", "")) if isinstance(block, dict) else str(block)
                for block in content
            )
        if role == "system":
            sys_entry: dict[str, Any] = {"role": "system", "content": str(content)}
            extra = getattr(msg, "additional_kwargs", None) or {}
            if isinstance(extra, dict) and extra.get("cache_control"):
                sys_entry["cache_control"] = extra["cache_control"]
            wire.append(sys_entry)
        elif role == "human":
            wire.append({"role": "user", "content": str(content)})
        elif role == "ai":
            entry: dict[str, Any] = {"role": "assistant", "content": str(content)}
            tool_calls = getattr(msg, "tool_calls", None) or []
            if tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": str(tc.get("id") or f"call_{idx}"),
                        "type": "function",
                        "function": {
                            "name": str(tc.get("name", "")),
                            "arguments": json.dumps(
                                tc.get("args") or {},
                                ensure_ascii=False,
                            ),
                        },
                    }
                    for idx, tc in enumerate(tool_calls, 1)
                ]
            wire.append(entry)
        elif role == "tool":
            wire.append(
                {
                    "role": "tool",
                    "tool_call_id": str(getattr(msg, "tool_call_id", "") or ""),
                    "content": str(content),
                }
            )
    return wire


def _recent_tool_calls_from_lc(messages: list[Any]) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    for msg in messages:
        if getattr(msg, "type", "") == "ai":
            for tc in getattr(msg, "tool_calls", None) or []:
                name = str(tc.get("name", ""))
                args = tc.get("args") or {}
                calls.append((name, canonical_tool_args(args)))
    return calls


def _build_heare_chat_model_class() -> type:
    from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, ToolCallChunk
    from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult

    class _HeareChatModel(BaseChatModel):
        """Thin BaseChatModel adapter over ``heare.reactive.agent.llm.stream_chat_events``."""

        cfg: LLMConfig
        verbs: list[dict[str, Any]] = []
        temperature: float = 0.7
        timeout: float = 60.0

        @property
        def _llm_type(self) -> str:
            return f"heare-{self.cfg.provider}"

        def _generate(
            self,
            messages: list[BaseMessage],
            stop: list[str] | None = None,
            run_manager: CallbackManagerForLLMRun | None = None,
            **kwargs: Any,
        ) -> ChatResult:
            raise NotImplementedError("Use async astream/ainvoke")

        async def _astream(
            self,
            messages: list[BaseMessage],
            stop: list[str] | None = None,
            run_manager: AsyncCallbackManagerForLLMRun | None = None,
            **kwargs: Any,
        ) -> AsyncIterator[ChatGenerationChunk]:
            wire_messages = _lc_to_wire_messages(messages)
            tool_idx = 0
            async for event in stream_chat_events(
                wire_messages,
                self.cfg,
                tools=self.verbs or None,
                temperature=self.temperature,
                timeout=self.timeout,
            ):
                kind = event.get("type")
                if kind == "thinking":
                    text = str(event.get("text", ""))
                    if text:
                        chunk = AIMessageChunk(content="", additional_kwargs={"thinking": text})
                        yield ChatGenerationChunk(message=chunk)
                elif kind == "delta":
                    text = str(event.get("text", ""))
                    if text:
                        chunk = AIMessageChunk(content=text)
                        if run_manager is not None:
                            await run_manager.on_llm_new_token(text)
                        yield ChatGenerationChunk(message=chunk)
                elif kind == "tool_call":
                    raw_args = event.get("arguments")
                    args_str = (
                        raw_args
                        if isinstance(raw_args, str)
                        else json.dumps(raw_args or {}, ensure_ascii=False)
                    )
                    call_id = str(event.get("id") or f"call_{tool_idx + 1}")
                    tc_chunk = ToolCallChunk(
                        name=str(event.get("name", "")),
                        args=args_str,
                        id=call_id,
                        index=tool_idx,
                    )
                    tool_idx += 1
                    yield ChatGenerationChunk(
                        message=AIMessageChunk(content="", tool_call_chunks=[tc_chunk])
                    )
                elif kind == "usage":
                    usage_payload = {k: v for k, v in event.items() if k != "type"}
                    yield ChatGenerationChunk(
                        message=AIMessageChunk(
                            content="",
                            response_metadata={"heare_usage": usage_payload},
                        )
                    )

        async def _agenerate(
            self,
            messages: list[BaseMessage],
            stop: list[str] | None = None,
            run_manager: AsyncCallbackManagerForLLMRun | None = None,
            **kwargs: Any,
        ) -> ChatResult:
            merged: AIMessageChunk | None = None
            async for gen_chunk in self._astream(
                messages, stop=stop, run_manager=run_manager, **kwargs
            ):
                msg_chunk = gen_chunk.message
                if isinstance(msg_chunk, AIMessageChunk):
                    merged = msg_chunk if merged is None else merged + msg_chunk
            if merged is None:
                ai_msg = AIMessage(content="")
            else:
                ai_msg = AIMessage(
                    content=merged.content,
                    tool_calls=list(getattr(merged, "tool_calls", None) or []),
                    response_metadata=dict(getattr(merged, "response_metadata", None) or {}),
                )
            return ChatResult(generations=[ChatGeneration(message=ai_msg)])

    return _HeareChatModel


class GraphRuntime:
    """Lazy-initialized 4-node LangGraph runner with SQLite/Memory checkpointing."""

    def __init__(
        self,
        settings: Any,
        *,
        provider: str | None = None,
        tools: Tools | None = None,
        checkpoint_db: Path | None = None,
        max_keep: int = _DEFAULT_MAX_KEEP,
        handoff_messages: int = _DEFAULT_HANDOFF_MESSAGES,
        handoff_chars: int = _DEFAULT_HANDOFF_CHARS,
        max_tool_steps: int = _DEFAULT_MAX_TOOL_STEPS,
        on_verb: Callable[[str, dict[str, Any]], None] | None = None,
        approval_gate: Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str]]] | None = None,
    ) -> None:
        self._settings = settings
        self._provider = provider
        self._tools = tools
        self._checkpoint_db = checkpoint_db
        self._max_keep = max_keep
        self._handoff_messages = handoff_messages
        self._handoff_chars = handoff_chars
        self._max_tool_steps = max_tool_steps
        self._on_verb = on_verb
        self._approval_gate = approval_gate

        self._init_lock = asyncio.Lock()
        self._exit_stack: AsyncExitStack | None = None
        self._checkpointer: Any = None
        self._graph: Any = None
        self._chat_model_cls: type | None = None
        self._nudges_by_session: dict[str, NudgeTracker] = {}

    def _nudge_tracker(self, session_id: str) -> NudgeTracker:
        tracker = self._nudges_by_session.get(session_id)
        if tracker is None:
            tracker = NudgeTracker()
            self._nudges_by_session[session_id] = tracker
        return tracker

    async def ensure_graph(self) -> Any:
        if self._graph is not None:
            return self._graph
        async with self._init_lock:
            if self._graph is not None:
                return self._graph
            stack: AsyncExitStack | None = None
            try:
                if self._checkpoint_db is not None:
                    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

                    self._checkpoint_db.parent.mkdir(parents=True, exist_ok=True)
                    stack = AsyncExitStack()
                    saver = await stack.enter_async_context(
                        AsyncSqliteSaver.from_conn_string(str(self._checkpoint_db))
                    )
                    self._exit_stack = stack
                    self._checkpointer = saver
                else:
                    from langgraph.checkpoint.memory import MemorySaver

                    self._checkpointer = MemorySaver()
                self._chat_model_cls = _build_heare_chat_model_class()
                self._graph = self._build_graph(self._checkpointer)
                return self._graph
            except Exception:
                if stack is not None:
                    await stack.aclose()
                self._exit_stack = None
                self._checkpointer = None
                self._graph = None
                raise

    async def aclose(self) -> None:
        if self._exit_stack is not None:
            await self._exit_stack.aclose()
            self._exit_stack = None
        self._checkpointer = None
        self._graph = None

    def _build_graph(self, checkpointer: Any) -> Any:
        from langchain_core.runnables import RunnableConfig as _RunnableConfig
        from langgraph.graph import END, START, StateGraph

        globals().setdefault("RunnableConfig", _RunnableConfig)

        state_type = get_graph_state_type()
        builder: Any = StateGraph(state_type)
        builder.add_node("prepare", self._node_prepare)
        builder.add_node("model", self._node_model)
        builder.add_node("tools", self._node_tools)
        builder.add_node("finalize", self._node_finalize)

        builder.add_edge(START, "prepare")
        builder.add_edge("prepare", "model")
        builder.add_conditional_edges(
            "model",
            self._route_after_model,
            {
                "tools": "tools",
                "finalize": "finalize",
            },
        )
        builder.add_edge("tools", "model")
        builder.add_edge("finalize", END)
        return builder.compile(checkpointer=checkpointer)

    async def _node_prepare(
        self, state: dict[str, Any], config: RunnableConfig
    ) -> dict[str, Any]:
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
        from langgraph.graph.message import REMOVE_ALL_MESSAGES, RemoveMessage

        cfg_data = (config or {}).get("configurable", {})
        raw_messages: list[dict[str, Any]] = list(cfg_data.get("raw_messages") or [])
        verbs: list[dict[str, Any]] = list(cfg_data.get("verbs") or [])
        api_style = str(cfg_data.get("api_style") or "openai")
        is_urgent_voice = bool(cfg_data.get("is_urgent_voice", False))
        is_background = bool(cfg_data.get("is_background", False))
        channel = str(cfg_data.get("channel") or "").strip()
        if self._tools is not None and hasattr(self._tools, "reset_turn"):
            self._tools.reset_turn()

        system_parts: list[str] = []
        non_system: list[Any] = []
        for msg in raw_messages:
            role = str(msg.get("role", ""))
            content = msg.get("content") or ""
            if role == "system":
                if content:
                    system_parts.append(str(content))
            elif role == "user":
                non_system.append(HumanMessage(content=str(content)))
            elif role == "assistant":
                raw_calls = msg.get("tool_calls") or []
                lc_calls = []
                for idx, call in enumerate(raw_calls, 1):
                    fn = call.get("function") or {}
                    lc_calls.append(
                        {
                            "id": str(call.get("id") or f"call_{idx}"),
                            "name": str(fn.get("name") or call.get("name") or ""),
                            "args": _parse_tool_args(fn.get("arguments", call.get("arguments"))),
                        }
                    )
                non_system.append(AIMessage(content=str(content), tool_calls=lc_calls))
            elif role == "tool":
                non_system.append(
                    ToolMessage(
                        content=str(content),
                        tool_call_id=str(msg.get("tool_call_id") or ""),
                        name=str(msg.get("name") or "tool"),
                    )
                )

        static_system, dynamic_state = split_system_context("\n\n".join(system_parts))
        pinned = list(state.get("pinned_invariants") or [])
        handoff_summary = str(state.get("handoff_summary") or "")

        compacted, new_summary = compact_messages(
            non_system,
            pinned_invariants=pinned,
            existing_summary=handoff_summary,
            max_keep=self._max_keep,
        )

        dynamic_blocks: list[str] = []
        if pinned:
            dynamic_blocks.append("[invariants]\n" + "\n".join(pinned) + "\n[/invariants]")
        if new_summary and new_summary != handoff_summary:
            dynamic_blocks.append(f"[compacted]\n{new_summary}\n[/compacted]")
        elif handoff_summary:
            dynamic_blocks.append(f"[handoff]\n{handoff_summary}\n[/handoff]")
        if dynamic_state:
            dynamic_blocks.append(dynamic_state)
        if channel:
            dynamic_blocks.append(f"[channel]{channel}[/channel]")

        verb_names = {
            str((v.get("function") or {}).get("name") or "")
            for v in verbs
            if isinstance(v, dict)
        }
        last_user_text = next(
            (
                str(getattr(m, "content", "") or "")
                for m in reversed(compacted)
                if getattr(m, "type", "") == "human"
            ),
            "",
        )
        session_id = str(state.get("session_id") or "default")
        nudge = self._nudge_tracker(session_id).maybe_nudge(
            last_user_text,
            has_memory_tool="memory" in verb_names,
            has_skills_tool="skills" in verb_names,
            is_urgent_voice=is_urgent_voice,
            is_background=is_background,
        )
        if nudge:
            dynamic_blocks.append(nudge)

        if dynamic_blocks:
            state_msg = HumanMessage(content="\n\n".join(dynamic_blocks))
            last_human_idx = max(
                (i for i, m in enumerate(compacted) if getattr(m, "type", "") == "human"),
                default=None,
            )
            if last_human_idx is not None:
                compacted.insert(last_human_idx, state_msg)
            else:
                compacted.append(state_msg)

        prepared: list[Any] = [RemoveMessage(id=REMOVE_ALL_MESSAGES)]
        if static_system:
            extra = (
                {"cache_control": {"type": "ephemeral"}}
                if api_style == "anthropic"
                else {}
            )
            prepared.append(SystemMessage(content=static_system, additional_kwargs=extra))
        prepared.extend(compacted)

        return {
            "messages": prepared,
            "handoff_summary": new_summary,
            "tool_steps": 0,
            "force_answer": False,
            "pending_external_calls": [],
            "usage": {},
            "verbs": verbs,
            "api_style": api_style,
            "static_system": static_system,
            "dynamic_state": dynamic_state,
            "toolset": "voice" if (is_urgent_voice or channel == "voice") else None,
            "acted": False,
        }

    async def _node_model(
        self, state: dict[str, Any], config: RunnableConfig
    ) -> dict[str, Any]:
        cfg = resolve_llm(self._settings, self._provider)
        force_answer = bool(state.get("force_answer"))
        verbs = [] if force_answer else list(state.get("verbs") or [])
        assert self._chat_model_cls is not None
        llm = self._chat_model_cls(cfg=cfg, verbs=verbs)

        # Pass through astream so LangGraph's stream_mode="messages" emits chunks live.
        merged: Any = None
        async for chunk in llm.astream(state["messages"], config=config):
            merged = chunk if merged is None else merged + chunk

        from langchain_core.messages import AIMessage

        if merged is None:
            ai_msg = AIMessage(content="")
            usage: dict[str, Any] = {}
        else:
            meta = dict(getattr(merged, "response_metadata", None) or {})
            usage = dict(meta.get("heare_usage") or {})
            ai_msg = AIMessage(
                content=merged.content,
                tool_calls=list(getattr(merged, "tool_calls", None) or []),
                response_metadata=meta,
            )
        return {
            "messages": [ai_msg],
            "usage": usage,
        }

    def _route_after_model(self, state: dict[str, Any]) -> str:
        if state.get("force_answer") or self._tools is None:
            return "finalize"
        messages = state.get("messages") or []
        if not messages:
            return "finalize"
        last = messages[-1]
        tool_calls = getattr(last, "tool_calls", None) or []
        if not tool_calls:
            return "finalize"
        toolset = state.get("toolset")
        verbs_map = self._tools.verbs(toolset=toolset) if toolset is not None else self._tools.verbs()
        if all(str(tc.get("name", "")) in verbs_map for tc in tool_calls):
            return "tools"
        return "finalize"

    async def _node_tools(
        self, state: dict[str, Any]
    ) -> dict[str, Any]:
        from langchain_core.messages import ToolMessage

        assert self._tools is not None
        toolset = state.get("toolset")
        messages = list(state.get("messages") or [])
        last = messages[-1]
        tool_calls = list(getattr(last, "tool_calls", None) or [])
        recent = _recent_tool_calls_from_lc(messages[:-1])
        verbs_map = self._tools.verbs(toolset=toolset) if toolset is not None else self._tools.verbs()

        force_answer = False
        acted = bool(state.get("acted"))
        acknowledging = self._tools.acknowledging()
        # Check all approvals up-front so an interrupt() never leaves earlier
        # tools in the same batch half-executed before resume replays the node.
        declined_ids: dict[str, str] = {}
        if self._approval_gate is not None:
            for idx, tc in enumerate(tool_calls, 1):
                name = str(tc.get("name", ""))
                needs_approval = name in acknowledging or (
                    hasattr(self._tools, "requires_approval")
                    and self._tools.requires_approval(name)
                )
                if not needs_approval or name not in verbs_map:
                    continue
                call_id = str(tc.get("id") or f"call_{idx}")
                args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                allowed, reason = await self._approval_gate(name, args)
                if not allowed:
                    from langgraph.types import interrupt

                    decision = interrupt(
                        {
                            "kind": "approval",
                            "tool": name,
                            "arguments": args,
                            "reason": reason,
                        }
                    )
                    if not _is_approved(decision):
                        declined_ids[call_id] = reason or "cancelled"

        # Prepare tool executions, then run them concurrently when multiple are called.
        pending_runs: list[tuple[int, str, str, dict[str, Any], Any]] = []
        results_by_idx: dict[int, Any] = {}
        for idx, tc in enumerate(tool_calls, 1):
            name = str(tc.get("name", ""))
            call_id = str(tc.get("id") or f"call_{idx}")
            args = tc.get("args") if isinstance(tc.get("args"), dict) else {}

            if call_id in declined_ids:
                results_by_idx[idx] = ToolMessage(
                    content=f"User declined {name}: {declined_ids[call_id]}.",
                    tool_call_id=call_id,
                    name=name,
                )
                continue

            cycle = _detect_repeating_cycle(recent, name, args)
            if cycle:
                force_answer = True
                results_by_idx[idx] = ToolMessage(
                    content=(
                        f"Loop guard triggered ({cycle}). "
                        "Stop calling tools and answer the user directly now."
                    ),
                    tool_call_id=call_id,
                    name=name,
                )
                continue

            recent.append((name, canonical_tool_args(args)))
            session_id = str(state.get("session_id") or "default")
            self._nudge_tracker(session_id).note_tool_used(name)
            if self._on_verb is not None:
                self._on_verb(name, args)
            entry = verbs_map.get(name)
            if entry is None:
                results_by_idx[idx] = ToolMessage(
                    content=f"Unknown tool: {name}", tool_call_id=call_id, name=name
                )
                continue
            if name in acknowledging:
                acted = True
            _schema, handler = entry
            pending_runs.append((idx, name, call_id, args, handler))

        async def _exec_one(
            idx: int, name: str, call_id: str, args: dict[str, Any], handler: Any
        ) -> tuple[int, Any]:
            try:
                result = str(await handler(args))
            except Exception as exc:
                logger.exception("tool %s failed", name)
                result = f"Tool {name} failed: {exc}"
            return idx, ToolMessage(content=result, tool_call_id=call_id, name=name)

        if len(pending_runs) == 1:
            idx, msg = await _exec_one(*pending_runs[0])
            results_by_idx[idx] = msg
        elif pending_runs:
            done = await asyncio.gather(*(_exec_one(*item) for item in pending_runs))
            for idx, msg in done:
                results_by_idx[idx] = msg

        out_messages = [results_by_idx[i] for i in range(1, len(tool_calls) + 1)]

        next_steps = int(state.get("tool_steps") or 0) + 1
        if next_steps >= self._max_tool_steps:
            force_answer = True

        return {
            "messages": out_messages,
            "tool_steps": next_steps,
            "force_answer": force_answer,
            "acted": acted,
        }

    async def _node_finalize(self, state: dict[str, Any]) -> dict[str, Any]:
        messages = list(state.get("messages") or [])
        pending: list[dict[str, Any]] = []
        if messages:
            last = messages[-1]
            if getattr(last, "type", "") == "ai":
                for idx, tc in enumerate(getattr(last, "tool_calls", None) or [], 1):
                    pending.append(
                        {
                            "type": "tool_call",
                            "id": str(tc.get("id") or f"call_{idx}"),
                            "name": str(tc.get("name", "")),
                            "arguments": dict(tc.get("args") or {}),
                        }
                    )

        total_chars = sum(len(str(getattr(m, "content", "") or "")) for m in messages)
        session_epoch = int(state.get("session_epoch") or 0)
        handoff_summary = str(state.get("handoff_summary") or "")
        pinned = list(state.get("pinned_invariants") or [])
        if len(messages) >= self._handoff_messages or total_chars >= self._handoff_chars:
            handoff_summary = build_handoff_summary(
                messages,
                existing_summary=handoff_summary,
                pinned_invariants=pinned,
            )
            session_epoch += 1

        return {
            "pending_external_calls": pending,
            "handoff_summary": handoff_summary,
            "session_epoch": session_epoch,
        }
