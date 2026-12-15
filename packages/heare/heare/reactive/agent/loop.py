"""Single pure-Python reactive agent loop over ``llm.stream_chat_events`` and ``Toolbox``.

Replaces ``LangGraph`` / ``LangChain`` with direct ``dict`` wire messages while
preserving prompt-cache splitting, zero-LLM compaction, cycle detection,
up-front approval gates, parallel tool execution, and session handoffs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from heare.core.forms import Tools, public_result
from heare.reactive.agent.graph_state import (
    NudgeTracker,
    _detect_repeating_cycle,
    build_handoff_summary,
    canonical_tool_args,
    compact_messages,
    prune_tool_results,
    split_system_context,
    summarize_compaction,
)
from heare.reactive.agent.llm import estimate_cost, resolve_llm, stream_chat_events
from heare.reactive.agent.ttsr import StreamGuard

logger = logging.getLogger("heare.reactive.agent")

# A coding hand behind a part is named ``mcp__<part>__<skill>``; the plain
# skill name is what a local toolset uses. Ordinary chat keeps the short
# cap, and a turn that touches code may keep going.
_CODING_TOOL_NAMES = (
    "read_file",
    "write_file",
    "edit_file",
    "apply_patch",
    "glob",
    "grep",
    "list_dir",
    "run",
    "git_diff",
)


def is_coding_tool(name: str) -> bool:
    """Whether a tool name is one of the native coding hands."""
    name = str(name or "")
    return any(
        name == suffix or name.endswith("__" + suffix)
        for suffix in _CODING_TOOL_NAMES
    )


def _is_approved(decision: Any) -> bool:
    """Interpret a human-in-the-loop resume decision across voice/text channels."""
    if isinstance(decision, dict):
        decision = decision.get("approved", decision.get("allow"))
    if isinstance(decision, bool):
        return decision
    text = str(decision or "").strip()
    low = text.lower()
    if low in {"yes", "y", "ok", "true", "allow", "approve"}:
        return True
    if low in {"no", "n", "false", "deny", "reject"}:
        return False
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


def _recent_tool_calls(messages: list[dict[str, Any]]) -> list[tuple[str, str]]:
    recent: list[tuple[str, str]] = []
    for msg in messages:
        if msg.get("role") != "assistant":
            continue
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            name = str(fn.get("name") or tc.get("name") or "")
            args = _parse_tool_args(fn.get("arguments", tc.get("arguments")))
            recent.append((name, canonical_tool_args(args)))
    return recent


def _failed_tool_names(messages: list[dict[str, Any]]) -> list[str]:
    """Tools whose result is a failure, so a final answer cannot claim done."""
    failed: list[str] = []
    for msg in messages:
        if msg.get("role") != "tool":
            continue
        content = str(msg.get("content") or "")
        if content.startswith("Tool ") and " failed:" in content:
            name = content[5:].split(" failed:", 1)[0]
            if name and name not in failed:
                failed.append(name)
    return failed


def _assistant_tool_call_msg(text: str, tool_calls: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": text,
        "tool_calls": [
            {
                "id": str(tc.get("id") or f"call_{idx}"),
                "type": "function",
                "function": {
                    "name": str(tc.get("name") or ""),
                    "arguments": json.dumps(
                        _parse_tool_args(tc.get("arguments")),
                        ensure_ascii=False,
                    ),
                },
            }
            for idx, tc in enumerate(tool_calls, 1)
        ],
    }


class _PausedStore:
    """Paused runs that survive a brain restart, in the same SQLite file."""

    def __init__(self, path: Path | str) -> None:
        self.path = str(path)

    def _connect(self) -> sqlite3.Connection:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        db.execute(
            "CREATE TABLE IF NOT EXISTS paused_runs ("
            "thread_id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated REAL NOT NULL)"
        )
        return db

    def save(self, thread_id: str, run: "_PausedRun") -> None:
        payload = json.dumps(asdict(run), ensure_ascii=False)
        with self._connect() as db:
            db.execute(
                "INSERT INTO paused_runs(thread_id, payload, updated) VALUES (?,?,strftime('%s','now')) "
                "ON CONFLICT(thread_id) DO UPDATE SET payload=excluded.payload, updated=excluded.updated",
                (thread_id, payload),
            )

    def load(self, thread_id: str) -> "_PausedRun | None":
        try:
            with self._connect() as db:
                row = db.execute(
                    "SELECT payload FROM paused_runs WHERE thread_id=?", (thread_id,)
                ).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        try:
            return _PausedRun(**json.loads(row[0]))
        except (TypeError, ValueError, KeyError):
            return None

    def drop(self, thread_id: str) -> None:
        try:
            with self._connect() as db:
                db.execute("DELETE FROM paused_runs WHERE thread_id=?", (thread_id,))
        except sqlite3.Error:
            pass


@dataclass
class _PausedRun:
    wire_messages: list[dict[str, Any]]
    verbs: list[dict[str, Any]]
    toolset: str | None
    assistant_text: str
    internal_calls: list[dict[str, Any]]
    external_calls: list[dict[str, Any]]
    pending_idx: int
    declined_ids: dict[str, str]
    tool_steps: int
    session_id: str
    session_epoch: int
    handoff_summary: str
    pinned_invariants: list[str]
    acted: bool = False
    work: bool = False


class AgentLoop:
    """Stateless-per-turn reactive loop with pause/resume for tool approvals."""

    def __init__(
        self,
        settings: Any,
        *,
        provider: str | None = None,
        model: str | None = None,
        max_cost: float = 0.0,
        steer: Callable[[], Awaitable[str | None]] | None = None,
        tools: Tools | None = None,
        checkpoint_db: Any | None = None,
        on_verb: Callable[[str, dict[str, Any], str], None] | None = None,
        on_verb_result: Callable[[str, dict[str, Any], bool, float, str, str], None] | None = None,
        approval_gate: Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str]]] | None = None,
        max_tool_steps: int = 8,
        max_work_steps: int = 24,
        max_keep: int = 16,
        handoff_messages: int = 24,
        handoff_chars: int = 48_000,
        context_chars: int = 48_000,
    ) -> None:
        self._settings = settings
        self._paused_store = _PausedStore(checkpoint_db) if checkpoint_db else None
        self._provider = provider
        self._model = model
        self._max_cost = max(0.0, float(max_cost or 0.0))
        self._steer = steer
        self._tools = tools
        self._on_verb = on_verb
        self._on_verb_result = on_verb_result
        self._approval_gate = approval_gate
        self._max_tool_steps = max_tool_steps
        self._max_work_steps = max_work_steps
        self._max_keep = max_keep
        self._context_chars = max(8_000, int(context_chars or 0))
        self._handoff_messages = handoff_messages
        self._handoff_chars = handoff_chars
        self._nudges: dict[str, NudgeTracker] = {}
        self._paused: dict[str, _PausedRun] = {}
        # The conversation the room keeps: the loop owns it, Core only reads it.
        self.history: list[dict[str, str]] = []

    def _prune_cache_dir(self) -> Path | None:
        mem = getattr(self._settings, "memory_dir", "")
        if not mem:
            return None
        return Path(str(mem)).expanduser().parent / "cache" / "pruned"

    def _nudge_tracker(self, session_id: str) -> NudgeTracker:
        tracker = self._nudges.get(session_id)
        if tracker is None:
            tracker = NudgeTracker()
            self._nudges[session_id] = tracker
        return tracker

    def _verbs_map(self, toolset: str | None) -> dict[str, tuple[dict, Callable[[dict], Awaitable[str]]]]:
        if self._tools is None:
            return {}
        if toolset is not None:
            try:
                return self._tools.verbs(toolset=toolset)
            except TypeError:
                return self._tools.verbs()
        return self._tools.verbs()

    def _is_internal_tool(self, name: str, verbs_map: dict[str, Any]) -> bool:
        if name not in verbs_map or self._tools is None:
            return False
        if name in self._tools.acknowledging():
            return True
        if hasattr(self._tools, "requires_approval") and self._tools.requires_approval(name):
            return True
        if hasattr(self._tools, "lookup"):
            return bool(self._tools.lookup(name))
        return True

    def _needs_approval(self, name: str) -> bool:
        if self._tools is None:
            return False
        gate_required = getattr(self._tools, "gate_required", None)
        if callable(gate_required):
            return bool(gate_required(name))
        if name in self._tools.acknowledging():
            return True
        return bool(
            hasattr(self._tools, "requires_approval") and self._tools.requires_approval(name)
        )

    def _prepare_messages(
        self,
        raw_messages: list[dict[str, Any]],
        verbs: list[dict[str, Any]],
        *,
        api_style: str,
        session_id: str,
        pinned_invariants: list[str],
        handoff_summary: str,
        channel: str,
        is_urgent_voice: bool,
        is_background: bool,
    ) -> tuple[list[dict[str, Any]], str]:
        if not is_background and self._tools is not None and hasattr(self._tools, "reset_turn"):
            self._tools.reset_turn()

        system_parts: list[str] = []
        non_system: list[dict[str, Any]] = []
        for msg in raw_messages:
            role = str(msg.get("role", ""))
            content = msg.get("content") or ""
            if role == "system":
                if content:
                    system_parts.append(str(content))
            else:
                non_system.append(dict(msg))

        static_system, dynamic_state = split_system_context("\n\n".join(system_parts))
        compacted, new_summary = compact_messages(
            non_system,
            pinned_invariants=pinned_invariants,
            existing_summary=handoff_summary,
            max_keep=self._max_keep,
        )

        dynamic_blocks: list[str] = []
        if pinned_invariants:
            dynamic_blocks.append("[invariants]\n" + "\n".join(pinned_invariants) + "\n[/invariants]")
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
                str(m.get("content") or "")
                for m in reversed(compacted)
                if m.get("role") == "user"
            ),
            "",
        )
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
            state_msg = {"role": "user", "content": "\n\n".join(dynamic_blocks)}
            last_user_idx = max(
                (i for i, m in enumerate(compacted) if m.get("role") == "user"),
                default=None,
            )
            if last_user_idx is not None:
                compacted.insert(last_user_idx, state_msg)
            else:
                compacted.append(state_msg)

        prepared: list[dict[str, Any]] = []
        if static_system:
            sys_msg: dict[str, Any] = {"role": "system", "content": static_system}
            if api_style == "anthropic":
                sys_msg["cache_control"] = {"type": "ephemeral"}
            prepared.append(sys_msg)
        prepared.extend(compacted)
        return prepared, new_summary

    async def _run_loop(
        self,
        wire_messages: list[dict[str, Any]],
        verbs: list[dict[str, Any]],
        *,
        toolset: str | None,
        thread_id: str,
        session_id: str,
        session_epoch: int,
        handoff_summary: str,
        pinned_invariants: list[str],
        guard: StreamGuard | None = None,
        ttsr_retried: bool = False,
        tool_steps: int = 0,
        acted: bool = False,
        work: bool = False,
        force_answer: bool = False,
        on_iteration: Callable[[], None] | None = None,
        on_skill_write: Callable[[], None] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        started_stream = False
        saw_tools = False
        finalized = False
        had_text_before_tool = False
        failed_tools = _failed_tool_names(wire_messages)
        spent = 0.0
        while True:
            if on_iteration is not None:
                on_iteration()
            if self._max_cost and spent >= self._max_cost:
                yield {"type": "delta",
                       "text": "Stopped: the cost cap for this run was reached."}
                return
            if self._steer is not None:
                steered = await self._steer()
                if steered:
                    wire_messages.append({
                        "role": "user",
                        "content": f"Steering from the person: «{steered}»",
                    })
                    yield {"type": "steered", "text": steered}
            if self._context_chars:
                wire_messages = prune_tool_results(
                    wire_messages,
                    self._context_chars,
                    cache_dir=self._prune_cache_dir(),
                )
            cfg = resolve_llm(self._settings, self._provider, self._model)
            offered = None if force_answer else (verbs or None)
            text_parts: list[str] = []
            tool_calls: list[dict[str, Any]] = []

            async for ev in stream_chat_events(wire_messages, cfg, tools=offered):
                kind = ev.get("type")
                if kind == "thinking":
                    yield ev
                elif kind == "delta":
                    chunk = str(ev.get("text") or "")
                    if chunk:
                        if guard is not None:
                            violated = guard.check(chunk)
                            if violated is not None and not started_stream and not ttsr_retried:
                                yield {"type": "_ttsr_retry", "rule": violated}
                                return
                        started_stream = True
                        if had_text_before_tool:
                            if not chunk[0].isspace():
                                yield {"type": "delta", "text": "\n\n"}
                            had_text_before_tool = False
                        text_parts.append(chunk)
                        yield {"type": "delta", "text": chunk}
                elif kind == "tool_call":
                    tool_calls.append(dict(ev))
                elif kind == "usage":
                    price = ev.get("cost_usd")
                    if price is None:
                        price = estimate_cost(
                            cfg, int(ev.get("input_tokens") or 0),
                            int(ev.get("output_tokens") or 0),
                        )
                    spent += max(0.0, float(price or 0.0))
                    yield ev

            assistant_text = "".join(text_parts)
            if not tool_calls or force_answer:
                if assistant_text:
                    wire_messages.append({"role": "assistant", "content": assistant_text})
                    break
                # A tool phase that ends with no words must not become an
                # empty turn. Ask once with tools withdrawn; a failure is
                # named so the model cannot answer as if it succeeded.
                if saw_tools and not finalized:
                    finalized = True
                    note = (
                        "The tool phase ended without an answer. Answer now from "
                        "the tool results."
                    )
                    if failed_tools:
                        note += (
                            " These tools failed: "
                            + ", ".join(failed_tools)
                            + ". Report the failure; do not claim success."
                        )
                    else:
                        note += " If the work is not verified, say so."
                    wire_messages.append({"role": "user", "content": note})
                    force_answer = True
                    continue
                break

            saw_tools = True
            if not work:
                work = any(is_coding_tool(str(tc.get("name") or "")) for tc in tool_calls)

            verbs_map = self._verbs_map(toolset)
            internal_calls = [
                tc for tc in tool_calls if self._is_internal_tool(str(tc.get("name") or ""), verbs_map)
            ]
            external_calls = [
                tc for tc in tool_calls if not self._is_internal_tool(str(tc.get("name") or ""), verbs_map)
            ]

            if not internal_calls:
                for call in external_calls:
                    yield {
                        **call,
                        "arguments": _parse_tool_args(call.get("arguments")),
                    }
                break

            declined_ids: dict[str, str] = {}
            if self._approval_gate is not None:
                for idx, tc in enumerate(internal_calls, 1):
                    name = str(tc.get("name") or "")
                    if not self._needs_approval(name):
                        continue
                    args = _parse_tool_args(tc.get("arguments"))
                    allowed, reason = await self._approval_gate(name, args)
                    if not allowed:
                        paused = _PausedRun(
                            wire_messages=wire_messages,
                            verbs=verbs,
                            toolset=toolset,
                            assistant_text=assistant_text,
                            internal_calls=internal_calls,
                            external_calls=external_calls,
                            pending_idx=idx,
                            declined_ids=declined_ids,
                            tool_steps=tool_steps,
                            session_id=session_id,
                            session_epoch=session_epoch,
                            handoff_summary=handoff_summary,
                            pinned_invariants=pinned_invariants,
                            acted=acted,
                            work=work,
                        )
                        self._remember_paused(thread_id, paused)
                        yield {
                            "type": "interrupt",
                            "thread_id": thread_id,
                            "payload": {
                                "kind": "approval",
                                "tool": name,
                                "arguments": args,
                                "reason": reason,
                            },
                        }
                        return

            tool_msgs, step_acted, step_force, step_failed = await self._execute_internal_batch(
                wire_messages=wire_messages,
                internal_calls=internal_calls,
                verbs_map=verbs_map,
                declined_ids=declined_ids,
                session_id=session_id,
                on_skill_write=on_skill_write,
            )
            acted = acted or step_acted
            failed_tools.extend(name for name in step_failed if name not in failed_tools)
            if step_acted:
                yield {"type": "acted"}

            wire_messages.append(_assistant_tool_call_msg(assistant_text, internal_calls))
            wire_messages.extend(tool_msgs)
            tool_steps += 1
            if assistant_text.strip() and not assistant_text.endswith("\n"):
                had_text_before_tool = True

            for call in external_calls:
                yield {
                    **call,
                    "arguments": _parse_tool_args(call.get("arguments")),
                }
            if external_calls:
                break

            force_answer = step_force or tool_steps >= (
                self._max_work_steps if work else self._max_tool_steps
            )

        handoff = await self._maybe_handoff(
            wire_messages,
            session_epoch=session_epoch,
            handoff_summary=handoff_summary,
            pinned_invariants=pinned_invariants,
            cfg=cfg,
        )
        if handoff is not None:
            yield handoff

    async def _maybe_handoff(
        self,
        wire_messages: list[dict[str, Any]],
        *,
        session_epoch: int,
        handoff_summary: str,
        pinned_invariants: list[str],
        cfg: Any = None,
    ) -> dict[str, Any] | None:
        total_chars = sum(len(str(m.get("content") or "")) for m in wire_messages)
        if len(wire_messages) < self._handoff_messages and total_chars <= self._handoff_chars:
            return None
        if cfg is None:
            try:
                cfg = resolve_llm(self._settings, self._provider, self._model)
            except Exception:
                cfg = None
        summary = ""
        api_key = str(getattr(cfg, "api_key", "") or "").strip() if cfg is not None else ""
        if api_key and api_key not in {"test", "test-key"}:
            try:
                summary = await summarize_compaction(
                    wire_messages,
                    existing_summary=handoff_summary,
                    cfg=cfg,
                    stream_fn=stream_chat_events,
                )
            except Exception:
                logger.warning(
                    "LLM compaction failed; falling back to deterministic handoff",
                    exc_info=True,
                )
                summary = ""
        if not summary.strip():
            summary = build_handoff_summary(
                wire_messages,
                existing_summary=handoff_summary,
                pinned_invariants=pinned_invariants,
            )
        return {
            "type": "_handoff",
            "session_epoch": session_epoch + 1,
            "handoff_summary": summary,
        }

    async def _execute_internal_batch(
        self,
        *,
        wire_messages: list[dict[str, Any]],
        internal_calls: list[dict[str, Any]],
        verbs_map: dict[str, tuple[dict, Callable[[dict], Awaitable[str]]]],
        declined_ids: dict[str, str],
        session_id: str,
        on_skill_write: Callable[[], None] | None = None,
    ) -> tuple[list[dict[str, Any]], bool, bool, list[str]]:
        recent = _recent_tool_calls(wire_messages)
        acknowledging = self._tools.acknowledging() if self._tools is not None else set()
        force_answer = False
        acted = False
        pending_runs: list[tuple[int, str, str, dict[str, Any], Callable[[dict], Awaitable[str]]]] = []
        results_by_idx: dict[int, dict[str, Any]] = {}

        for idx, tc in enumerate(internal_calls, 1):
            name = str(tc.get("name") or "")
            call_id = str(tc.get("id") or f"call_{idx}")
            args = _parse_tool_args(tc.get("arguments"))

            if call_id in declined_ids:
                results_by_idx[idx] = {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": f"User declined {name}: {declined_ids[call_id]}.",
                }
                continue

            cycle = _detect_repeating_cycle(recent, name, args)
            if cycle:
                force_answer = True
                results_by_idx[idx] = {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": (
                        f"Loop guard triggered ({cycle}). "
                        "Stop calling tools and answer the user directly now."
                    ),
                }
                continue

            recent.append((name, canonical_tool_args(args)))
            self._nudge_tracker(session_id).note_tool_used(name)
            if self._on_verb is not None:
                self._on_verb(name, args, call_id)
            entry = verbs_map.get(name)
            if entry is None:
                results_by_idx[idx] = {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": f"Unknown tool: {name}",
                }
                continue
            if name in acknowledging:
                acted = True
            _schema, handler = entry
            pending_runs.append((idx, name, call_id, args, handler))

        async def _exec_one(
            idx: int,
            name: str,
            call_id: str,
            args: dict[str, Any],
            handler: Callable[[dict], Awaitable[str]],
        ) -> tuple[int, dict[str, Any], str | None]:
            failed: str | None = None
            started = time.monotonic()
            try:
                result = str(await handler(args))
            except Exception as exc:
                logger.exception("tool %s failed", name)
                result = f"Tool {name} failed: {exc}"
                failed = name
            if result.startswith(("Tool ", "Failed:")) and (
                    " failed:" in result or result.startswith("Failed:")):
                failed = name
            if self._on_verb_result is not None:
                self._on_verb_result(name, args, failed is None,
                                     round((time.monotonic() - started) * 1000.0, 1),
                                     public_result(args, result), call_id)
            if (
                failed is None
                and on_skill_write is not None
                and name == "skills"
                and str(args.get("action") or "").strip().lower()
                in {"create", "patch", "update", "write_file"}
            ):
                on_skill_write()
            return idx, {
                "role": "tool",
                "tool_call_id": call_id,
                "name": name,
                "content": result,
            }, failed

        failures: list[str] = []
        if len(pending_runs) == 1:
            idx, msg, failed = await _exec_one(*pending_runs[0])
            results_by_idx[idx] = msg
            if failed:
                failures.append(failed)
        elif pending_runs:
            done = await asyncio.gather(*(_exec_one(*item) for item in pending_runs))
            for idx, msg, failed in done:
                results_by_idx[idx] = msg
                if failed:
                    failures.append(failed)

        return (
            [results_by_idx[i] for i in range(1, len(internal_calls) + 1)],
            acted,
            force_answer,
            failures,
        )

    async def run(
        self,
        raw_messages: list[dict[str, Any]],
        verbs: list[dict[str, Any]],
        *,
        thread_id: str,
        session_id: str,
        session_epoch: int,
        handoff_summary: str,
        pinned_invariants: list[str],
        channel: str = "",
        toolset: str | None = None,
        is_urgent_voice: bool = False,
        is_background: bool = False,
        guard: StreamGuard | None = None,
        ttsr_retried: bool = False,
        on_iteration: Callable[[], None] | None = None,
        on_skill_write: Callable[[], None] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        # A paused approval is not stale merely because another turn started:
        # the person may still answer it, and dropping it here made the later
        # resume silently do nothing.
        cfg = resolve_llm(self._settings, self._provider, self._model)
        resolved_toolset = toolset if toolset is not None else (
            "voice" if (is_urgent_voice or channel == "voice") else None
        )
        wire_messages, new_summary = self._prepare_messages(
            raw_messages,
            verbs,
            api_style=cfg.api_style,
            session_id=session_id,
            pinned_invariants=pinned_invariants,
            handoff_summary=handoff_summary,
            channel=channel,
            is_urgent_voice=is_urgent_voice,
            is_background=is_background,
        )
        async for ev in self._run_loop(
            wire_messages,
            verbs,
            toolset=resolved_toolset,
            thread_id=thread_id,
            session_id=session_id,
            session_epoch=session_epoch,
            handoff_summary=new_summary,
            pinned_invariants=pinned_invariants,
            guard=guard,
            ttsr_retried=ttsr_retried,
            on_iteration=on_iteration,
            on_skill_write=on_skill_write,
        ):
            yield ev

    async def complete(
        self,
        raw_messages: list[dict[str, Any]],
        verbs: list[dict[str, Any]] | None = None,
        *,
        thread_id: str = "complete",
        session_id: str = "default",
        session_epoch: int = 0,
        handoff_summary: str = "",
        pinned_invariants: list[str] | None = None,
        channel: str = "",
        toolset: str | None = None,
        is_urgent_voice: bool = False,
        is_background: bool = True,
        guard: StreamGuard | None = None,
        ttsr_retried: bool = False,
        on_iteration: Callable[[], None] | None = None,
        on_skill_write: Callable[[], None] | None = None,
    ) -> str:
        """Consume ``run()`` to completion and return the accumulated text."""
        resolved_verbs = (
            [schema for schema, _fn in self._verbs_map(toolset).values()]
            if verbs is None
            else list(verbs)
        )
        parts: list[str] = []
        async for ev in self.run(
            raw_messages,
            resolved_verbs,
            thread_id=thread_id,
            session_id=session_id,
            session_epoch=session_epoch,
            handoff_summary=handoff_summary,
            pinned_invariants=list(pinned_invariants or []),
            channel=channel,
            toolset=toolset,
            is_urgent_voice=is_urgent_voice,
            is_background=is_background,
            guard=guard,
            ttsr_retried=ttsr_retried,
            on_iteration=on_iteration,
            on_skill_write=on_skill_write,
        ):
            if ev.get("type") == "delta":
                parts.append(str(ev.get("text") or ""))
        return "".join(parts).strip()

    def _remember_paused(self, thread_id: str, run: _PausedRun) -> None:
        self._paused[thread_id] = run
        if self._paused_store is not None:
            self._paused_store.save(thread_id, run)

    def _forget_paused(self, thread_id: str) -> None:
        if thread_id not in self._paused and self._paused_store is not None:
            self._paused_store.drop(thread_id)

    async def resume(
        self,
        answer: Any,
        *,
        thread_id: str,
        guard: StreamGuard | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        paused = self._paused.pop(thread_id, None)
        if paused is None and self._paused_store is not None:
            paused = self._paused_store.load(thread_id)
        if paused is None:
            return
        verbs_map = self._verbs_map(paused.toolset)
        internal_calls = paused.internal_calls
        external_calls = paused.external_calls
        work = paused.work or any(
            is_coding_tool(str(tc.get("name") or ""))
            for tc in (*internal_calls, *external_calls)
        )
        pending_tc = internal_calls[paused.pending_idx - 1]
        pending_id = str(pending_tc.get("id") or f"call_{paused.pending_idx}")
        if not _is_approved(answer):
            paused.declined_ids[pending_id] = "cancelled"

        if self._approval_gate is not None:
            for idx in range(paused.pending_idx + 1, len(internal_calls) + 1):
                tc = internal_calls[idx - 1]
                name = str(tc.get("name") or "")
                if not self._needs_approval(name):
                    continue
                args = _parse_tool_args(tc.get("arguments"))
                allowed, reason = await self._approval_gate(name, args)
                if not allowed:
                    paused.pending_idx = idx
                    self._remember_paused(thread_id, paused)
                    yield {
                        "type": "interrupt",
                        "thread_id": thread_id,
                        "payload": {
                            "kind": "approval",
                            "tool": name,
                            "arguments": args,
                            "reason": reason,
                        },
                    }
                    return

        tool_msgs, step_acted, step_force, _step_failed = await self._execute_internal_batch(
            wire_messages=paused.wire_messages,
            internal_calls=internal_calls,
            verbs_map=verbs_map,
            declined_ids=paused.declined_ids,
            session_id=paused.session_id,
        )
        acted = paused.acted or step_acted
        if step_acted:
            yield {"type": "acted"}

        paused.wire_messages.append(
            _assistant_tool_call_msg(paused.assistant_text, internal_calls)
        )
        paused.wire_messages.extend(tool_msgs)
        tool_steps = paused.tool_steps + 1

        for call in external_calls:
            yield {
                **call,
                "arguments": _parse_tool_args(call.get("arguments")),
            }
        if external_calls:
            handoff = await self._maybe_handoff(
                paused.wire_messages,
                session_epoch=paused.session_epoch,
                handoff_summary=paused.handoff_summary,
                pinned_invariants=paused.pinned_invariants,
            )
            if handoff is not None:
                yield handoff
            self._forget_paused(thread_id)
            return

        async for ev in self._run_loop(
            paused.wire_messages,
            paused.verbs,
            toolset=paused.toolset,
            thread_id=thread_id,
            session_id=paused.session_id,
            session_epoch=paused.session_epoch,
            handoff_summary=paused.handoff_summary,
            pinned_invariants=paused.pinned_invariants,
            guard=guard,
            ttsr_retried=True,
            tool_steps=tool_steps,
            acted=acted,
            work=work,
            force_answer=step_force or tool_steps >= (
                self._max_work_steps if work else self._max_tool_steps
            ),
        ):
            yield ev
        self._forget_paused(thread_id)
