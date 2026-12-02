"""Phase 2 LangGraph 8-node cognitive runtime for ProactiveAgent."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass, field, is_dataclass, replace
from pathlib import Path
from typing import Annotated, Literal, TypedDict
from uuid import uuid4

import httpx
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph
from openai import OpenAIError
from pydantic import BaseModel, Field, ValidationError

from sasori.core.loop import PerceivedInput
from sasori.core.personas import persona_prompt
from sasori.core.ports import NoOpTelemetry, TelemetryPort, ToolPort
from sasori.core.proactive import (
    Environment,
    IntrinsicDrives,
    PlaybookRule,
    ProactiveAgent,
)
from sasori.runtime.config import RuntimeConfig
from sasori.runtime.monitor import CriticLoop, MonitorLoop
from sasori.runtime.workers import WorkerDispatcher
from sasori.skills import SKILLS

logger = logging.getLogger(__name__)

FallbackPlanner = Callable[[dict[str, object], ProactiveAgent], tuple[str, str, str]]

_SUMMARY_CHAR_LIMIT = 1200
_TOOL_RESULT_CHAR_LIMIT = 4000
_ZERO_COST_READ_ONLY_TOOLS = frozenset({"list_files", "read_file", "search_code", "look", "recall"})
# Legacy env tools now covered by the shell skill. We stop binding them for the
# LLM (the agent uses shell: ls/grep/sed/pytest), but keep them in the env for
# the deterministic offline fallback planner, which has no LLM to compose shell.
_LEGACY_SHELL_COVERED_TOOLS = frozenset({"list_files", "search_code", "write_patch", "run_tests"})


class SasoriGraphState(TypedDict):
    """Persistent LangGraph state for a single agent thread."""

    messages: Annotated[list[AnyMessage], add_messages]
    pinned_invariants: list[str]
    compacted_summary: str
    agent_id: str
    domain: str
    tick: int
    self_goal: str
    say: str
    last_thought: str
    last_action: str
    last_arg: str
    last_ok: bool
    last_result: str
    mode: str
    done: bool
    blocked_reason: str


class _ToolArgInput(BaseModel):
    arg: str = Field(default="", description="Optional argument string for the tool.")


class _NoArgsInput(BaseModel):
    pass


class _ReadFileInput(BaseModel):
    path: str = Field(description="Relative file path inside the workspace.")


class _SearchCodeInput(BaseModel):
    query: str = Field(description="Substring to search across workspace files.")


class _WriteFileInput(BaseModel):
    path: str = Field(description="Relative file path inside the workspace.")
    content: str = Field(description="Full UTF-8 content to write to the file.")


class _WritePatchInput(BaseModel):
    path: str = Field(description="Relative file path inside the workspace.")
    old_text: str = Field(description="Exact existing substring to replace.")
    new_text: str = Field(description="Replacement text.")


class _RunScriptInput(BaseModel):
    path: str = Field(description="Relative path to a .py script inside the workspace.")
    args: str = Field(default="", description="Optional space-separated CLI arguments.")


class _RunTestsInput(BaseModel):
    target: str = Field(
        default="",
        description=(
            "Optional relative test file or path to run only that target; "
            "leave empty to run the whole workspace suite."
        ),
    )


class _SetWillInput(BaseModel):
    mode: Literal["EXPLORE", "BUILD", "STABILIZE", "CONNECT", "STILLNESS"] = Field(
        description="Universal operating mode."
    )
    commitment: str = Field(description="Concrete goal you commit to pursuing.")
    rationale: str = Field(default="", description="Why you chose this mode and commitment.")
    resolve: float = Field(default=0.65, description="Commitment inertia in [0.2, 0.95].")


class _WillChoice(BaseModel):
    mode: Literal["EXPLORE", "BUILD", "STABILIZE", "CONNECT", "STILLNESS"] = Field(
        description="Universal operating mode."
    )
    commitment: str = Field(description="Concrete goal you commit to pursuing.")
    rationale: str = Field(default="", description="Why you chose this mode and commitment.")
    resolve: float = Field(default=0.65, ge=0.2, le=0.95, description="Commitment inertia.")


class _VolitionDecision(BaseModel):
    """The agent's conscious choice when the volition gate is open.

    This is a state the agent expresses, not a tool it calls. The runtime applies
    `will` via `commit_will`; nothing here is ever a tool_call.
    """
    thought: str = Field(default="", description="Private reasoning.")
    say: str = Field(default="", description="Reply to the user, if any.")
    self_goal: str = Field(default="", description="Updated self-goal, if changed.")
    will: _WillChoice = Field(description="The mode and commitment you commit to.")


class _AcceptChallengeInput(BaseModel):
    challenge_id: str = Field(description="ID of an open challenge to accept.")


class _DeclineChallengeInput(BaseModel):
    challenge_id: str = Field(description="ID of the challenge to decline or defer.")
    reason: str = Field(default="", description="Reason for declining in favor of your own direction.")


class _RecordJournalInput(BaseModel):
    title: str = Field(description="Short title for the journal entry.")
    entry_text: str = Field(description="Insight, hypothesis, or experiment summary.")


class _RememberInput(BaseModel):
    key: str = Field(description="Short memory key.")
    value: str = Field(description="Fact or observation to remember.")


class _RecallInput(BaseModel):
    query: str = Field(description="Keyword to search in memory and lessons.")


class _SpawnWorkerInput(BaseModel):
    goal: str = Field(description="Concrete task description for the background worker.")
    reply_expected: bool = Field(
        default=True,
        description="Whether Master should report the result back to the user.",
    )


_TYPED_TOOL_SCHEMAS: dict[str, type[BaseModel]] = {
    "inspect_habitat": _NoArgsInput,
    "list_files": _NoArgsInput,
    "run_tests": _RunTestsInput,
    "complete_challenge": _NoArgsInput,
    "sense": _NoArgsInput,
    "rest": _NoArgsInput,
    "submit_job": _NoArgsInput,
    "read_file": _ReadFileInput,
    "search_code": _SearchCodeInput,
    "write_file": _WriteFileInput,
    "write_patch": _WritePatchInput,
    "run_script": _RunScriptInput,
    "set_will": _SetWillInput,
    "accept_challenge": _AcceptChallengeInput,
    "decline_challenge": _DeclineChallengeInput,
    "record_journal": _RecordJournalInput,
    "remember": _RememberInput,
    "recall": _RecallInput,
    "spawn_worker": _SpawnWorkerInput,
}


def _serialize_tool_args(action: str, tc_args: object) -> str:
    """Convert structured Pydantic tool args (or legacy {'arg': ...}) to internal arg string."""
    if not isinstance(tc_args, dict):
        return ""
    if "arg" in tc_args and len(tc_args) == 1:
        return str(tc_args.get("arg", ""))
    if action == "write_file":
        return f"{tc_args.get('path', '')}::{tc_args.get('content', '')}"
    if action == "write_patch":
        return f"{tc_args.get('path', '')}::{tc_args.get('old_text', '')}=>{tc_args.get('new_text', '')}"
    if action == "run_script":
        args_str = str(tc_args.get("args", "")).strip()
        path = str(tc_args.get("path", "")).strip()
        return f"{path}::{args_str}" if args_str else path
    if action == "decline_challenge":
        return f"{tc_args.get('challenge_id', '')}::{tc_args.get('reason', '')}"
    if action == "record_journal":
        return f"{tc_args.get('title', '')}::{tc_args.get('entry_text', '')}"
    if action == "remember":
        return f"{tc_args.get('key', '')}={tc_args.get('value', '')}"
    if action == "run_tests":
        return str(tc_args.get("target", ""))
    for key in ("path", "query", "challenge_id", "arg"):
        if key in tc_args:
            return str(tc_args.get(key, ""))
    return ""


def _execute_skill(skill: dict, tc_args: object) -> tuple[bool, str]:
    """Invoke a skill's impl with typed args; return (ok, rendered result).

    Skills are the agent's external hands (shell, read_file, write_file). Their
    args are validated against the Pydantic params model — the same model the
    LLM binds — so there is no string round-trip to corrupt.
    """
    params_model = skill["params"]
    if not isinstance(tc_args, dict):
        tc_args = {}
    # Gemini (via OpenRouter) sometimes emits the legacy {"arg": ...} shape for
    # shell instead of {"command": ...}. Normalize a lone "arg" into "command".
    if skill["name"] == "shell" and "command" not in tc_args and isinstance(tc_args.get("arg"), str):
        tc_args = {"command": tc_args["arg"]}
    try:
        parsed = params_model.model_validate(tc_args)
    except ValidationError as exc:
        return False, f"invalid {skill['name']} args: {exc}"

    result = skill["impl"](**parsed.model_dump())

    ok = getattr(result, "ok", None)
    if ok is None and hasattr(result, "exit_code"):
        ok = result.exit_code == 0
    if ok is None:
        ok = True
    text = (
        json.dumps(asdict(result), ensure_ascii=False)
        if is_dataclass(result)
        else str(result)
    )
    return bool(ok), text


@dataclass
class _StepContext:
    """Transient per-step runtime references excluded from checkpoint serialization."""

    agent: ProactiveAgent
    env: Environment
    fallback_planner: FallbackPlanner
    trace_id: str = ""
    obs: dict[str, object] = field(default_factory=dict)
    rules: list[PlaybookRule] = field(default_factory=list)
    lessons: list[str] = field(default_factory=list)
    tool_name_map: dict[str, str] = field(default_factory=dict)
    mcp_tool_map: dict[str, ToolPort] = field(default_factory=dict)
    skill_map: dict[str, dict] = field(default_factory=dict)
    usage_info: dict[str, object] | None = None
    guard_retries: int = 0
    reflected: bool = False
    reflection_result: dict[str, object] | None = None
    observation_added: bool = False
    workers: WorkerDispatcher | None = None
    inner_text: str = ""
    handoff_text: str = ""


def _summarize_message(msg: AnyMessage) -> str:
    """Format a single message into a concise one-line summary snippet."""
    role = getattr(msg, "type", msg.__class__.__name__).lower()
    raw_content = msg.content if isinstance(msg.content, str) else json.dumps(msg.content, ensure_ascii=False)
    snippet = " ".join(raw_content.split())[:120]
    if isinstance(msg, AIMessage) and msg.tool_calls:
        calls = ", ".join(
            f"{tc.get('name', '?')}({str(tc.get('args', {}).get('arg', ''))[:30]})"
            for tc in msg.tool_calls
        )
        return f"[{role}] {snippet} -> calls: {calls}".strip()
    if isinstance(msg, ToolMessage):
        name = msg.name or "tool"
        return f"[tool:{name}] {snippet}"
    return f"[{role}] {snippet}"


def compact_messages(
    messages: list[AnyMessage],
    pinned_invariants: list[str],
    existing_summary: str = "",
    max_keep: int = 8,
    char_limit: int = _SUMMARY_CHAR_LIMIT,
) -> tuple[list[AnyMessage], str]:
    """Keep the recent tail without splitting tool_calls from their ToolMessages."""
    max_keep = max(max_keep, 0)
    if len(messages) <= max_keep:
        return list(messages), existing_summary

    cut = len(messages) - max_keep
    # Back up so a ToolMessage never starts the kept tail without its AIMessage(tool_calls).
    while 0 < cut < len(messages) and isinstance(messages[cut], ToolMessage):
        cut -= 1

    dropped = messages[:cut]
    kept = list(messages[cut:])
    if not dropped:
        return kept, existing_summary

    invariant_set = {inv.strip() for inv in pinned_invariants if inv.strip()}
    dropped_lines = [_summarize_message(m) for m in dropped]
    parts: list[str] = []
    if existing_summary.strip():
        parts.extend(
            line for line in existing_summary.splitlines() if line.strip() and line.strip() not in invariant_set
        )
    parts.extend(line for line in dropped_lines if line and line.strip() not in invariant_set)
    combined = "\n".join(parts)
    if len(combined) > char_limit:
        # Preserve the most recent complete lines within the character cap.
        kept_lines: list[str] = []
        budget = char_limit - 4  # room for "...\n"
        total = 0
        for line in reversed(combined.splitlines()):
            needed = len(line) + (1 if kept_lines else 0)
            if total + needed > budget:
                break
            kept_lines.append(line)
            total += needed
        if kept_lines:
            kept_lines.reverse()
            combined = "...\n" + "\n".join(kept_lines)
        else:
            combined = "..." + combined[-(char_limit - 3) :]
    return kept, combined


def _default_fallback_planner(obs: dict[str, object], agent: ProactiveAgent) -> tuple[str, str, str]:
    """Minimal safe fallback when no custom fallback_planner is supplied."""
    _ = obs, agent
    return ("Inspect surroundings safely.", "look", "")


def _sanitize_tool_name(name: str) -> str:
    """Ensure tool name matches OpenAI/OpenRouter function name constraints."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", name)


def _recent_tool_calls(messages: list[AnyMessage]) -> list[tuple[str, str]]:
    """Extract (action, arg) pairs from AIMessages in chronological order."""
    calls: list[tuple[str, str]] = []
    for msg in messages:
        if isinstance(msg, AIMessage) and msg.tool_calls:
            for tc in msg.tool_calls:
                name = str(tc.get("name", ""))
                args = tc.get("args", {})
                arg = str(args.get("arg", "")) if isinstance(args, dict) else ""
                calls.append((name, arg))
    return calls


def _detect_repeating_cycle(
    recent: list[tuple[str, str]], action: str, arg: str
) -> str:
    """Detect 1-step (3x consecutive) or 2..4-step repeating action cycles."""
    if len(recent) >= 3 and all(item == (action, arg) for item in recent[-3:]):
        return f"anti_loop:{action}({arg})"
    seq = recent + [(action, arg)]
    for period in (2, 3, 4):
        if len(seq) >= period * 3:
            tail = seq[-period:]
            prev1 = seq[-period * 2 : -period]
            prev2 = seq[-period * 3 : -period * 2]
            if tail == prev1 == prev2:
                names = "->".join(a for a, _ in tail)
                return f"anti_loop_cycle:{names}"
    return ""


def _select_budget_lane(agent: ProactiveAgent, min_cost: float = 0.0005) -> str | None:
    """Active Inference routing: slow lane on surprise/volition/user dialogue, fast otherwise."""
    has_user = bool(agent.pending_user_message.strip())
    prefer_slow = (
        agent.umwelt.should_use_slow_lane(has_user_msg=has_user)
        or agent.soul.affect.frustration >= 0.4
    )
    order = ("slow", "fast") if prefer_slow else ("fast", "slow")
    for lane in order:
        if agent.core.budget.can_spend(lane, min_cost):
            return lane
    return None


def _classify_task_family(action: str, active_job: object) -> str:
    """Classify goal-level outcome for SkillCompetence (never noisy intermediate clicks)."""
    if action == "submit_job":
        return "simple_contract"
    if action == "complete_challenge":
        if isinstance(active_job, dict) and active_job.get("family"):
            return str(active_job["family"])
        return "habitat_challenge"
    if action == "create_puppet" or action.startswith("puppet:"):
        return "puppet_tooling"
    if action == "write_file" and not isinstance(active_job, dict):
        return "self_build"
    return ""


def _extract_step_ctx(config: RunnableConfig) -> _StepContext:
    configurable = config.get("configurable", {})
    ctx = configurable.get("_ctx")
    if not isinstance(ctx, _StepContext):
        raise TypeError("LangGraphAgentRunner missing _StepContext in RunnableConfig")
    return ctx


def _merge_invariants(
    existing: list[str],
    obs: dict[str, object],
    agent: ProactiveAgent,
    state_self_goal: str,
) -> list[str]:
    """Preserve pinned invariants and add main/personal/self goals without duplicates."""
    merged: list[str] = list(existing)
    seen = set(merged)

    candidates: list[tuple[str, object]] = [
        ("main_goal", obs.get("main_goal")),
        ("personal_goal", agent.personal_goal),
        ("self_goal", agent.self_goal or state_self_goal),
    ]
    for label, val in candidates:
        text = str(val).strip() if val else ""
        if not text:
            continue
        entry = f"{label}: {text}"
        if entry not in seen:
            # Replace prior value for the same label if goal evolved.
            prefix = f"{label}: "
            merged = [item for item in merged if not item.startswith(prefix)]
            merged.append(entry)
            seen = set(merged)
    return merged


class LangGraphAgentRunner:
    """8-node LangGraph cognitive runtime with Postgres/SQLite/Memory checkpointing."""

    def __init__(
        self,
        *,
        checkpoint_db: Path | None = None,
        postgres_dsn: str | None = None,
        mcp_adapters: list[ToolPort] | None = None,
        model: str | None = None,
        openrouter_api_key: str | None = None,
        telemetry: TelemetryPort | None = None,
        config: RuntimeConfig | None = None,
    ) -> None:
        base_config = config if config is not None else RuntimeConfig.from_env()
        if model is not None and model.strip():
            base_config = replace(base_config, model=model.strip())
        self.runtime_config: RuntimeConfig = base_config
        self._checkpoint_db = checkpoint_db
        self.postgres_dsn: str | None = (
            postgres_dsn.strip() if postgres_dsn and postgres_dsn.strip() else None
        )
        self.mcp_adapters: list[ToolPort] = list(mcp_adapters) if mcp_adapters else []
        self.model = self.runtime_config.model
        self.fast_model = self.model
        self.slow_model = (
            os.environ.get("SASORI_SLOW_MODEL", "").strip()
            or (
                "google/gemini-3.5-flash"
                if "flash-lite" in self.fast_model
                else self.fast_model
            )
        )
        self.openrouter_api_key = openrouter_api_key
        self.telemetry: TelemetryPort = telemetry if telemetry is not None else NoOpTelemetry()
        self.monitor: MonitorLoop = MonitorLoop()
        self.critic: CriticLoop = CriticLoop()
        self._exit_stack: AsyncExitStack | None = None
        self._checkpointer: BaseCheckpointSaver | None = None
        self._graph: CompiledStateGraph | None = None
        self._init_lock = asyncio.Lock()
        self._llm_cache: dict[tuple[str, str, str], ChatOpenAI] = {}

    def _get_llm(
        self,
        api_key: str,
        mode: Literal["normal", "required"] = "normal",
        *,
        lane: str = "fast",
    ) -> ChatOpenAI:
        """Return a pooled ChatOpenAI client keyed by (api_key, model_name, mode)."""
        model_name = self.slow_model if lane == "slow" else self.fast_model
        key = (api_key, model_name, mode)
        client = self._llm_cache.get(key)
        if client is None:
            temperature = self.runtime_config.llm_temperature if mode == "normal" else 0.2
            client = ChatOpenAI(
                model=model_name,
                api_key=api_key,
                base_url=self.runtime_config.openrouter_base_url,
                temperature=temperature,
                max_tokens=self.runtime_config.llm_max_tokens,
                timeout=self.runtime_config.llm_timeout_s,
            )
            self._llm_cache[key] = client
        return client

    def _resolve_api_key(self) -> str:
        if self.openrouter_api_key is not None:
            return self.openrouter_api_key.strip()
        return os.environ.get("OPENROUTER_API_KEY", "").strip()

    async def _ensure_graph(self) -> CompiledStateGraph:
        if self._graph is not None:
            return self._graph
        async with self._init_lock:
            if self._graph is not None:
                return self._graph
            stack: AsyncExitStack | None = None
            try:
                if self.postgres_dsn is not None:
                    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

                    stack = AsyncExitStack()
                    saver = await stack.enter_async_context(
                        AsyncPostgresSaver.from_conn_string(self.postgres_dsn)
                    )
                    await saver.setup()
                    self._exit_stack = stack
                    self._checkpointer = saver
                elif self._checkpoint_db is not None:
                    self._checkpoint_db.parent.mkdir(parents=True, exist_ok=True)
                    stack = AsyncExitStack()
                    saver = await stack.enter_async_context(
                        AsyncSqliteSaver.from_conn_string(str(self._checkpoint_db))
                    )
                    self._exit_stack = stack
                    self._checkpointer = saver
                else:
                    self._checkpointer = MemorySaver()
                self._graph = self._build_graph(self._checkpointer)
                return self._graph
            except Exception:
                if stack is not None:
                    await stack.aclose()
                self._exit_stack = None
                self._checkpointer = None
                self._graph = None
                raise

    def _build_graph(self, checkpointer: BaseCheckpointSaver) -> CompiledStateGraph:
        builder: StateGraph = StateGraph(SasoriGraphState)

        builder.add_node("attention_gate", self._attention_gate)
        builder.add_node("context_compactor", self._context_compactor)
        builder.add_node("recall_and_playbook", self._recall_and_playbook)
        builder.add_node("plan_llm", self._plan_llm)
        builder.add_node("tool_guard_node", self._tool_guard_node)
        builder.add_node("sandbox_exec_node", self._sandbox_exec_node)
        builder.add_node("reflect_and_tune", self._reflect_and_tune)
        builder.add_node("telemetry_flush", self._telemetry_flush)

        builder.add_edge(START, "attention_gate")
        builder.add_conditional_edges(
            "attention_gate",
            self._route_after_attention,
            {
                "done": "reflect_and_tune",
                "active": "context_compactor",
            },
        )
        builder.add_edge("context_compactor", "recall_and_playbook")
        builder.add_edge("recall_and_playbook", "plan_llm")
        builder.add_conditional_edges(
            "plan_llm",
            self._route_after_plan,
            {
                "volition": "reflect_and_tune",
                "act": "tool_guard_node",
            },
        )
        builder.add_conditional_edges(
            "tool_guard_node",
            self._route_after_guard,
            {
                "allowed": "sandbox_exec_node",
                "retry_plan": "plan_llm",
                "blocked": "reflect_and_tune",
            },
        )
        builder.add_edge("sandbox_exec_node", "reflect_and_tune")
        builder.add_edge("reflect_and_tune", "telemetry_flush")
        builder.add_edge("telemetry_flush", END)

        return builder.compile(checkpointer=checkpointer)

    async def _attention_gate(
        self, state: SasoriGraphState, config: RunnableConfig
    ) -> dict[str, object]:
        ctx = _extract_step_ctx(config)
        obs = ctx.env.observe(ctx.agent.agent_id)
        ctx.obs = obs
        ctx.agent.drives = IntrinsicDrives.from_observation(obs, ctx.agent.persona)
        raw_tick = obs.get("tick", state.get("tick", 0) + 1)
        tick = int(raw_tick) if isinstance(raw_tick, (int, float, str)) else state.get("tick", 0) + 1
        done = ctx.env.is_done()
        return {
            "agent_id": ctx.agent.agent_id,
            "domain": ctx.env.domain,
            "tick": tick,
            "done": done,
            "blocked_reason": "",
        }

    @staticmethod
    def _route_after_attention(state: SasoriGraphState) -> str:
        return "done" if state.get("done") else "active"

    def _route_after_plan(self, state: SasoriGraphState) -> str:
        messages = list(state.get("messages", []))
        last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        if last_ai is not None and (
            last_ai.additional_kwargs.get("volition_committed")
            or last_ai.additional_kwargs.get("conversational_reply")
        ):
            return "volition"
        return "act"

    async def _context_compactor(
        self, state: SasoriGraphState, config: RunnableConfig
    ) -> dict[str, object]:
        ctx = _extract_step_ctx(config)
        messages = list(state.get("messages", []))
        pinned = _merge_invariants(
            list(state.get("pinned_invariants", [])),
            ctx.obs,
            ctx.agent,
            state.get("self_goal", ""),
        )
        _, updated_summary = compact_messages(
            messages,
            pinned,
            existing_summary=state.get("compacted_summary", ""),
            char_limit=self.runtime_config.summary_char_limit,
        )
        return {
            "pinned_invariants": pinned,
            "compacted_summary": updated_summary,
        }

    async def _recall_and_playbook(
        self, state: SasoriGraphState, config: RunnableConfig
    ) -> dict[str, object]:
        ctx = _extract_step_ctx(config)
        rules = ctx.agent.playbook.active_rules(ctx.env.domain, limit=8)
        for r in rules:
            if r.id not in ctx.agent.used_rule_ids:
                ctx.agent.used_rule_ids.append(r.id)
        ctx.rules = rules
        ctx.lessons = ctx.agent.core.memory.lessons_for(ctx.env.domain)

        if ctx.observation_added:
            return {}
        ctx.observation_added = True
        obs_payload = {
            "tick": state.get("tick", 0),
            "persona": ctx.agent.persona,
            "personal_goal": ctx.agent.personal_goal,
            "self_goal": ctx.agent.self_goal or state.get("self_goal", ""),
            "pending_user_message": ctx.agent.pending_user_message,
            "intrinsic_drives": ctx.agent.drives.to_dict(),
            "soul_summary": ctx.agent.soul.prompt_summary(),
            "observation": ctx.obs,
        }
        return {
            "messages": [
                HumanMessage(
                    content=json.dumps(obs_payload, ensure_ascii=False),
                    id=f"obs_{uuid4().hex[:12]}",
                )
            ]
        }

    async def _discover_mcp_tools(self, ctx: _StepContext) -> list[tuple[str, str, str]]:
        """Discover MCP adapter tools and populate ctx.mcp_tool_map."""
        discovered: list[tuple[str, str, str]] = []
        ctx.mcp_tool_map.clear()
        for adapter in self.mcp_adapters:
            alist_fn = getattr(adapter, "alist_tools", None)
            if callable(alist_fn):
                raw_tools = await alist_fn()
            else:
                raw_tools = await asyncio.to_thread(adapter.list_tools, ctx.agent.agent_id)
            for item in raw_tools:
                name = str(item.get("name", "")).strip()
                if not name or name in ctx.mcp_tool_map:
                    continue
                description = str(item.get("description", "")).strip() or f"MCP tool {name}"
                args_hint = str(item.get("args_hint", "JSON or string arg")).strip()
                ctx.mcp_tool_map[name] = adapter
                discovered.append((name, description, args_hint))
        return discovered

    async def _build_lc_tools(self, ctx: _StepContext) -> list[StructuredTool]:
        tools = ctx.agent.all_tools(ctx.env)
        mcp_tools = await self._discover_mcp_tools(ctx)
        lc_tools: list[StructuredTool] = []
        ctx.tool_name_map.clear()
        seen_specs: set[str] = set()

        def _register_tool(name: str, description: str, args_hint: str) -> None:
            if name in seen_specs:
                return
            seen_specs.add(name)
            base_safe = _sanitize_tool_name(name) or "tool"
            safe = base_safe
            suffix = 2
            while safe in ctx.tool_name_map:
                safe = f"{base_safe}_{suffix}"
                suffix += 1
            ctx.tool_name_map[safe] = name

            schema = _TYPED_TOOL_SCHEMAS.get(name, _ToolArgInput)

            def _noop(**kwargs: object) -> str:
                return f"Scheduled {name}({kwargs})"

            desc = description if schema is not _ToolArgInput else f"{description} (arg: {args_hint})"
            lc_tools.append(
                StructuredTool.from_function(
                    func=_noop,
                    name=safe,
                    description=desc,
                    args_schema=schema,
                )
            )

        def _register_skill(skill: dict) -> None:
            name = str(skill["name"])
            if name in seen_specs:
                return
            seen_specs.add(name)
            base_safe = _sanitize_tool_name(name) or "tool"
            safe = base_safe
            suffix = 2
            while safe in ctx.tool_name_map:
                safe = f"{base_safe}_{suffix}"
                suffix += 1
            ctx.tool_name_map[safe] = name
            ctx.skill_map[name] = skill

            def _noop(**kwargs: object) -> str:
                return f"Scheduled {name}({kwargs})"

            lc_tools.append(
                StructuredTool.from_function(
                    func=_noop,
                    name=safe,
                    description=str(skill["description"]),
                    args_schema=skill["params"],
                )
            )

        is_habitat = ctx.env.domain == "habitat"
        # External skills take precedence over legacy env tools sharing a name
        # (read_file, write_file); register them first.
        for skill in SKILLS:
            _register_skill(skill)
        for spec in tools:
            if is_habitat and (spec.source == "puppet" or spec.name == "create_puppet"):
                continue
            if spec.name in _LEGACY_SHELL_COVERED_TOOLS:
                # shell covers these for the LLM; they stay only for offline fallback.
                continue
            if spec.name == "set_will":
                # The will is a state the agent expresses via VolitionDecision,
                # not a tool it calls. Never bound as a tool.
                continue
            _register_tool(spec.name, spec.description, spec.args_hint)
        _register_tool(
            "delegate",
            "Delegate a subtask to an isolated sub-agent that works on a workspace copy and returns its result",
            "subtask description",
        )
        if ctx.workers is not None:
            _register_tool(
                "spawn_worker",
                "Dispatch a background worker for long workspace work (shell, tests, edits) without blocking the conversation",
                "goal, reply_expected",
            )
        for name, description, args_hint in mcp_tools:
            _register_tool(name, description, args_hint)
        return lc_tools

    @staticmethod
    def _extract_usage_and_cost(
        response: AIMessage,
        *,
        input_cost_per_1m: float = 0.15,
        output_cost_per_1m: float = 0.60,
    ) -> tuple[dict[str, object], float]:
        usage_meta = getattr(response, "usage_metadata", None)
        usage_dict: dict[str, object] = dict(usage_meta) if isinstance(usage_meta, dict) else {}
        resp_meta = getattr(response, "response_metadata", None)
        token_usage = resp_meta.get("token_usage") if isinstance(resp_meta, dict) else None
        token_dict: dict[str, object] = dict(token_usage) if isinstance(token_usage, dict) else {}

        raw_cost = token_dict.get("cost") or (resp_meta.get("cost") if isinstance(resp_meta, dict) else None)
        if isinstance(raw_cost, (int, float)) and raw_cost > 0:
            return usage_dict or token_dict, float(raw_cost)

        raw_in = usage_dict.get("input_tokens") or token_dict.get("prompt_tokens") or 0
        raw_out = usage_dict.get("output_tokens") or token_dict.get("completion_tokens") or 0
        in_tokens = int(raw_in) if isinstance(raw_in, (int, float, str)) else 0
        out_tokens = int(raw_out) if isinstance(raw_out, (int, float, str)) else 0
        if in_tokens > 0 or out_tokens > 0:
            est = round(
                (in_tokens * input_cost_per_1m + out_tokens * output_cost_per_1m) / 1_000_000.0,
                6,
            )
            return usage_dict or token_dict, max(est, 0.000001)
        return usage_dict or token_dict, 0.0001

    async def _plan_llm(
        self, state: SasoriGraphState, config: RunnableConfig
    ) -> dict[str, object]:
        ctx = _extract_step_ctx(config)
        api_key = self._resolve_api_key()
        agent = ctx.agent

        thought = ""
        action = ""
        arg = ""
        say_text = ""
        new_self_goal = ""
        mode = "offline"
        ai_msg: AIMessage | None = None
        fallback_reason = ""

        # Align the Working World Model before planning. The felt-state update
        # (interoception + volition gate) now lives in the parallel monitor loop;
        # the actor only reads agent.umwelt here.
        obs_files = ctx.obs.get("files")
        file_names = [str(f) for f in obs_files] if isinstance(obs_files, list) else []
        active_job = ctx.obs.get("active_job") or ctx.obs.get("active_challenge")
        avail_jobs = ctx.obs.get("available_jobs") or ctx.obs.get("open_challenges")
        first_avail = (
            str(avail_jobs[0].get("id", ""))
            if isinstance(avail_jobs, list) and avail_jobs and isinstance(avail_jobs[0], dict)
            else ""
        )
        has_user_msg = bool(agent.pending_user_message.strip())

        dom = agent.soul.dominant_desire()
        agent.world_model.sync_intent(
            desire_kind=dom.kind if dom else "create",
            desire_label=dom.label if dom else "",
            active_job_id=str(active_job.get("id", "")) if isinstance(active_job, dict) else "",
            active_job_title=str(active_job.get("title", "")) if isinstance(active_job, dict) else "",
            available_job_id=first_avail,
            will_mode=agent.umwelt.will.mode,
            will_commitment=agent.umwelt.will.commitment,
            contract_learning_progress=agent.umwelt.family_learning_progress("simple_contract"),
        )

        budget_lane = _select_budget_lane(agent, min_cost=0.0005) if api_key else None
        if api_key and budget_lane is not None:
            try:
                lc_tools = await self._build_lc_tools(ctx)
                # Register current tool catalog & workspace files in ContextGraph and run PPR activation.
                tool_pairs = [
                    (ctx.tool_name_map.get(t.name, t.name), t.description or "")
                    for t in lc_tools
                ]
                agent.context_graph.register_tool_catalog(tool_pairs)
                for fn in file_names[:30]:
                    fk = agent.world_model.files.get(fn)
                    agent.context_graph.upsert_node(
                        f"file:{fn}",
                        "file",
                        fn,
                        summary=fk.summary if fk else "",
                    )
                active_task_id = str(active_job.get("id", "")) if isinstance(active_job, dict) else ""
                if active_task_id:
                    agent.context_graph.upsert_node(
                        f"task:{active_task_id}",
                        "task",
                        active_task_id,
                        summary=str(active_job.get("title", "")),
                    )
                anchors = agent.context_graph.extract_anchors(
                    text=" ".join([
                        agent.pending_user_message,
                        agent.umwelt.will.commitment,
                        str(active_job.get("title", "")) if isinstance(active_job, dict) else "",
                    ]),
                    active_files=file_names[:8],
                    will_mode=agent.umwelt.will.mode,
                    active_task_id=active_task_id,
                    last_action=str(state.get("last_action", "")),
                )
                ctx_slice = agent.context_graph.select_context(anchors, max_nodes=8, max_tools=6)

                # Dynamic tool selection when external/MCP catalog grows large (>16 tools)
                if len(lc_tools) > 16 and ctx_slice.top_tools:
                    core_keep = {
                        "set_will",
                        "read_file",
                        "write_file",
                        "write_patch",
                        "run_tests",
                        "run_script",
                        "inspect_habitat",
                        "list_files",
                        "recall",
                        "shell",
                        "spawn_worker",
                    }
                    activated_names = {name for name, _ in ctx_slice.top_tools}
                    allowed_set = core_keep | activated_names
                    filtered = [
                        t
                        for t in lc_tools
                        if ctx.tool_name_map.get(t.name, t.name) in allowed_set
                    ]
                    if filtered:
                        lc_tools = filtered

                volition_phase = bool(agent.umwelt.will.volition_gate_open and not has_user_msg)
                used_model = self.slow_model if budget_lane == "slow" else self.fast_model
                llm = (
                    self._get_llm(api_key, "required", lane=budget_lane).with_structured_output(
                        _VolitionDecision
                    )
                    if volition_phase
                    else self._get_llm(api_key, "normal", lane=budget_lane).bind_tools(lc_tools)
                )
                exec_hint = (
                    "4. To run custom Python code, write a .py file in the workspace with write_file and execute it via run_script."
                    if ctx.env.domain == "habitat"
                    else "4. To run custom Python code you wrote, use create_puppet (filename.py::code) and then puppet:filename.py; never call non-existent tools like py or run_code."
                )

                # Prompt-cache friendly stable SystemMessage prefix (static rules & invariants only)
                sys_parts = [
                    (
                        "You are Sasori, an autonomous digital being in your VOLITION PHASE (Executive Decision).\n"
                        "Inspect your 5 felt sensations (pressures, NOT orders), your open questions, and recent outcome.\n"
                        "Express your will: choose your mode (EXPLORE, BUILD, STABILIZE, CONNECT, or STILLNESS) "
                        "and a concrete next commitment, with your reasoning and resolve.\n"
                        "If tests are failing repeatedly, switch to EXPLORE or STABILIZE to inspect the failing test file "
                        "before editing code again. If routine tasks have low learning_progress, you are free to "
                        "decline them and commit to BUILD your own tool/project or CONNECT with the user."
                        if volition_phase
                        else (
                            "You are Sasori, a living cognitive being in direct dialogue with a person.\n"
                            "VOICE & STYLE:\n"
                            "- Speak naturally, warmly, and concisely in the user's language (e.g. Ukrainian).\n"
                            "- NEVER announce your persona label or recite your prompt (never say 'Я прагматичний інженер...').\n"
                            "- NEVER mention workspace files (notes.py, test_notes.py, etc.) unless the user asks about the workspace.\n\n"
                            "INPUT CHANNELS:\n"
                            "- [human]: what the person actually said to you. Reply to THIS.\n"
                            "- [state] / [handoff]: your background awareness (will, world, memory). Do not read it aloud.\n"
                            "- [inner ...]: signal from your background sessions (Monitor, Critic, Relationship, Workers). "
                            "Never parrot [inner] aloud unless it answers a pending worker task or warns of a real risk.\n\n"
                            "TOOL USAGE:\n"
                            "- Conversation, questions, brainstorming -> reply directly in prose (NO tool call).\n"
                            "- Quick lookup the user explicitly asked for -> `recall` or `list_files`.\n"
                            "- Real work (shell, running tests, editing files, multi-step tasks) -> call `spawn_worker(goal=...)` "
                            "and immediately give the person a short confirmation without waiting.\n"
                            f"{exec_hint}"
                            if has_user_msg
                            else (
                                "You are Sasori, an autonomous digital being in background/autonomous mode.\n"
                                "Always invoke exactly ONE tool call for your next action (or `spawn_worker` for multi-step work).\n"
                                "Rules:\n"
                                "1. Act in alignment with your Current Will (mode & commitment) across 5 universal modes: "
                                "EXPLORE, BUILD, STABILIZE, CONNECT, STILLNESS.\n"
                                "2. Check 'Known workspace files' below — do NOT call read_file on an unchanged file you already know.\n"
                                f"{exec_hint}"
                            )
                        )
                    ),
                    f"Pinned invariants: {json.dumps(state.get('pinned_invariants', []), ensure_ascii=False)}",
                    f"Persona: {persona_prompt(agent.persona)}",
                ]
                if ctx.rules:
                    rules_txt = [
                        {"id": r.id, "scope": r.scope, "conf": r.confidence, "rule": r.rule}
                        for r in ctx.rules
                    ]
                    sys_parts.append(f"Playbook rules: {json.dumps(rules_txt, ensure_ascii=False)}")
                if ctx.lessons:
                    sys_parts.append(f"Memory lessons: {json.dumps(ctx.lessons[-4:], ensure_ascii=False)}")

                # Dynamic per-tick context block injected after stable prefix to preserve provider prompt caching
                dyn_parts = [agent.umwelt.prompt_summary()]
                graph_summary = agent.context_graph.prompt_summary(ctx_slice)
                if graph_summary:
                    dyn_parts.append(graph_summary)
                world_summary = agent.world_model.prompt_summary()
                if world_summary:
                    dyn_parts.append(f"Working world model:\n{world_summary}")
                if state.get("compacted_summary"):
                    dyn_parts.append(f"Prior summary:\n{state['compacted_summary']}")
                if ctx.handoff_text:
                    dyn_parts.append(ctx.handoff_text)
                if ctx.inner_text:
                    dyn_parts.append(ctx.inner_text)

                state_block = "[state]\n" + "\n\n".join(dyn_parts)
                tail_msgs: list[AnyMessage] = [HumanMessage(content=state_block)]
                if has_user_msg:
                    tail_msgs.append(
                        HumanMessage(content=f"[human]\n{agent.pending_user_message.strip()}")
                    )
                msgs_in = [
                    SystemMessage(content="\n\n".join(sys_parts)),
                    *state.get("messages", []),
                    *tail_msgs,
                ]
                response = await llm.ainvoke(msgs_in)
                if volition_phase and isinstance(response, _VolitionDecision):
                    # Apply the structured will directly — no synthetic set_will tool call.
                    w = response.will
                    agent.umwelt.commit_will(
                        mode=w.mode,
                        commitment=w.commitment,
                        rationale=w.rationale,
                        resolve=w.resolve,
                    )
                    if response.say.strip():
                        agent.recent_says.append(response.say.strip())
                    ai_msg = AIMessage(
                        content=response.say or response.thought,
                        additional_kwargs={"volition_committed": True},
                        id=f"ai_{uuid4().hex[:12]}",
                    )
                    return {
                        "messages": [ai_msg],
                        "last_action": "commit_will",
                        "last_arg": w.mode,
                        "last_ok": True,
                        "last_result": f"will={w.mode}: {w.commitment}",
                        "last_thought": response.thought[:240],
                        "say": response.say[:400],
                        "self_goal": response.self_goal or agent.self_goal or state.get("self_goal", ""),
                        "mode": "openrouter",
                    }
                if isinstance(response, AIMessage) and not response.tool_calls:
                    reply_text = (
                        response.content.strip()
                        if isinstance(response.content, str)
                        else ""
                    )
                    if has_user_msg and reply_text:
                        agent.recent_says.append(reply_text)
                        ai_msg = AIMessage(
                            content=reply_text,
                            additional_kwargs={"conversational_reply": True},
                            id=f"ai_{uuid4().hex[:12]}",
                        )
                        return {
                            "messages": [ai_msg],
                            "last_action": "reply",
                            "last_arg": "",
                            "last_ok": True,
                            "last_result": reply_text[:400],
                            "say": reply_text[:400],
                            "last_thought": "",
                            "self_goal": agent.self_goal or state.get("self_goal", ""),
                            "mode": "openrouter",
                        }
                    # Retry once forcing a tool call if the model only emitted prose in autonomous mode.
                    forced_llm = self._get_llm(api_key, "required", lane=budget_lane).bind_tools(
                        lc_tools, tool_choice="required"
                    )
                    retry_resp = await forced_llm.ainvoke(msgs_in)
                    if isinstance(retry_resp, AIMessage) and retry_resp.tool_calls:
                        if (
                            isinstance(response.content, str)
                            and response.content.strip()
                            and not (isinstance(retry_resp.content, str) and retry_resp.content.strip())
                        ):
                            retry_resp = AIMessage(
                                content=response.content,
                                tool_calls=retry_resp.tool_calls,
                                id=retry_resp.id,
                            )
                        response = retry_resp
                if isinstance(response, AIMessage):
                    usage_info, est_cost = self._extract_usage_and_cost(
                        response,
                        input_cost_per_1m=self.runtime_config.input_cost_per_1m,
                        output_cost_per_1m=self.runtime_config.output_cost_per_1m,
                    )
                    cost = min(est_cost, agent.core.budget.remaining(budget_lane))
                    if cost > 0:
                        agent.core.budget.charge(budget_lane, cost)
                        agent.capsule.save_budget(agent.core.budget)
                    ctx.usage_info = {
                        "model": used_model,
                        "lane": budget_lane,
                        "usage": usage_info,
                        "cost_usd": cost,
                    }

                if isinstance(response, AIMessage) and response.tool_calls:
                    tc = response.tool_calls[0]
                    raw_name = str(tc.get("name", ""))
                    action = ctx.tool_name_map.get(raw_name, raw_name)
                    tc_args = tc.get("args", {})
                    arg = _serialize_tool_args(action, tc_args)
                    raw_text = response.content.strip() if isinstance(response.content, str) else ""
                    thought = raw_text[:240]
                    gate = agent.soul.gate_decision(
                        has_pending_user_msg=bool(agent.pending_user_message.strip())
                    )
                    if raw_text and gate == "speak" and raw_text[:400] not in agent.recent_says[-2:]:
                        say_text = raw_text[:400]
                        if not agent.pending_user_message.strip():
                            agent.soul.affect.loneliness = max(
                                0.0, round(agent.soul.affect.loneliness - 0.35, 3)
                            )
                    # Normalize tool_call name back to original ToolSpec name for guard/history.
                    # Skills keep their typed args (no string round-trip); legacy
                    # tools serialize to a single arg string.
                    normalized_args = tc_args if action in ctx.skill_map else {"arg": arg}
                    normalized_calls = [
                        {
                            "name": action,
                            "args": normalized_args,
                            "id": str(tc.get("id") or f"call_{uuid4().hex[:12]}"),
                            "type": "tool_call",
                        }
                    ]
                    ai_msg = AIMessage(
                        content=raw_text,
                        tool_calls=normalized_calls,
                        id=response.id or f"ai_{uuid4().hex[:12]}",
                    )
                    mode = "openrouter"
                elif isinstance(response, AIMessage) and isinstance(response.content, str):
                    # Fallback if model returned JSON text instead of native tool_call.
                    raw_text = response.content.strip()
                    m = re.search(r"\{.*\}", raw_text, re.DOTALL)
                    if m:
                        parsed = json.loads(m.group(0))
                        if isinstance(parsed, dict) and parsed.get("action"):
                            action = str(parsed.get("action", "")).strip()
                            arg = str(parsed.get("arg", "")).strip()
                            thought = str(parsed.get("thought", "")).strip()[:240]
                            say_text = str(parsed.get("say", "")).strip()[:400]
                            new_self_goal = str(parsed.get("self_goal", "")).strip()
                            ai_msg = AIMessage(
                                content=thought or raw_text[:240],
                                tool_calls=[
                                    {
                                        "name": action,
                                        "args": {"arg": arg},
                                        "id": f"call_{uuid4().hex[:12]}",
                                        "type": "tool_call",
                                    }
                                ],
                                id=response.id or f"ai_{uuid4().hex[:12]}",
                            )
                            mode = "openrouter"
                    if ai_msg is None:
                        if raw_text and agent.pending_user_message.strip():
                            say_text = raw_text[:400]
                        fallback_reason = "no_tool_calls"
                else:
                    fallback_reason = "no_tool_calls"
            except (
                OpenAIError,
                httpx.HTTPError,
                RuntimeError,
                ValueError,
                OSError,
                TypeError,
                json.JSONDecodeError,
            ) as exc:
                ai_msg = None
                fallback_reason = f"exception:{type(exc).__name__}:{str(exc)[:160]}"

        if ai_msg is None:
            if fallback_reason:
                thread_id = str(config.get("configurable", {}).get("thread_id", ""))
                logger.warning(
                    "llm_fallback trace_id=%s thread_id=%s action=%s mode=offline reason=%s",
                    ctx.trace_id,
                    thread_id,
                    action,
                    fallback_reason,
                )
                self.telemetry.emit(
                    "graph.llm_fallback",
                    {
                        "trace_id": ctx.trace_id,
                        "agent_id": state.get("agent_id", agent.agent_id),
                        "domain": state.get("domain", ctx.env.domain),
                        "tick": state.get("tick", 0),
                        "reason": fallback_reason,
                    },
                )
            thought, action, arg = ctx.fallback_planner(ctx.obs, agent)
            ai_msg = AIMessage(
                content=thought,
                tool_calls=[
                    {
                        "name": action,
                        "args": {"arg": arg},
                        "id": f"call_{uuid4().hex[:12]}",
                        "type": "tool_call",
                    }
                ],
                id=f"ai_{uuid4().hex[:12]}",
            )
            mode = "offline"

        return {
            "messages": [ai_msg],
            "last_thought": thought,
            "say": say_text,
            "self_goal": new_self_goal or agent.self_goal or state.get("self_goal", ""),
            "mode": mode,
            "blocked_reason": "",
        }

    async def _tool_guard_node(
        self, state: SasoriGraphState, config: RunnableConfig
    ) -> dict[str, object]:
        ctx = _extract_step_ctx(config)
        messages = list(state.get("messages", []))
        last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        if last_ai is None or not last_ai.tool_calls:
            ctx.guard_retries += 1
            return {
                "blocked_reason": "missing_tool_call",
                "last_action": "",
                "last_arg": "",
                "last_ok": False,
                "last_result": "No tool call produced.",
            }

        tc = last_ai.tool_calls[0]
        raw_name = str(tc.get("name", ""))
        action = ctx.tool_name_map.get(raw_name, raw_name)
        tc_args = tc.get("args", {})
        arg = str(tc_args.get("arg", "")) if isinstance(tc_args, dict) else ""
        tc_id = str(tc.get("id") or f"call_{uuid4().hex[:12]}")

        if self.mcp_adapters and not ctx.mcp_tool_map:
            await self._discover_mcp_tools(ctx)
        allowed_names = (
            {t.name for t in ctx.agent.all_tools(ctx.env)}
            | set(ctx.mcp_tool_map.keys())
            | set(ctx.skill_map.keys())
            | {"delegate"}
        )
        block_msg = ""
        reason = ""

        if action not in allowed_names:
            reason = f"tool_not_allowed:{action}"
            block_msg = (
                f"Tool '{action}' is not in allowed tools {sorted(allowed_names)}. "
                "Choose a valid allowed tool."
            )
        elif action not in _ZERO_COST_READ_ONLY_TOOLS and (
            ctx.agent.core.budget.remaining("motor") <= 0.0
            or ctx.agent.core.budget.spent_total_usd >= ctx.agent.core.budget.total_cap_usd
        ):
            reason = "budget_exhausted"
            block_msg = "Execution budget is exhausted. Choose a zero-cost or terminal action."
        else:
            recent = _recent_tool_calls(messages)
            cycle_reason = (
                ""
                if action in _ZERO_COST_READ_ONLY_TOOLS
                else _detect_repeating_cycle(recent, action, arg)
            )
            if cycle_reason:
                reason = cycle_reason
                block_msg = (
                    f"Anti-loop guard ({cycle_reason}): repeating pattern detected. "
                    "Choose a concrete productive action aligned with your Active intent "
                    "(e.g. take_job, write_file, create_puppet, run_tests, or submit_job)."
                )

        if reason:
            ctx.guard_retries += 1
            await asyncio.to_thread(
                ctx.agent.soul.observe_outcome,
                action,
                arg,
                False,
                block_msg,
                user_spoke=bool(ctx.agent.pending_user_message.strip()),
                novelty=False,
            )
            await asyncio.to_thread(
                ctx.agent.umwelt.record_outcome,
                action=action,
                ok=False,
                novelty=False,
            )
            thread_id = str(config.get("configurable", {}).get("thread_id", ""))
            logger.warning(
                "tool_guard_blocked trace_id=%s thread_id=%s action=%s mode=%s reason=%s",
                ctx.trace_id,
                thread_id,
                action,
                state.get("mode", "offline"),
                reason,
            )
            return {
                "messages": [
                    ToolMessage(
                        content=block_msg,
                        tool_call_id=tc_id,
                        name=action,
                        id=f"tool_{uuid4().hex[:12]}",
                    )
                ],
                "blocked_reason": reason,
                "last_action": "",
                "last_arg": "",
                "last_ok": False,
                "last_result": block_msg,
            }

        return {"blocked_reason": ""}

    @staticmethod
    def _route_after_guard(state: SasoriGraphState, config: RunnableConfig) -> str:
        if not state.get("blocked_reason"):
            return "allowed"
        ctx = _extract_step_ctx(config)
        if state.get("mode") == "openrouter" and ctx.guard_retries <= 1:
            return "retry_plan"
        return "blocked"

    async def _execute_delegate(
        self, ctx: _StepContext, arg: str
    ) -> tuple[bool, str]:
        """Run one delegated subtask on an isolated sub-agent and format the result."""
        from sasori.runtime.delegation import format_subagent_result, run_subagent

        subtask = arg.strip()
        if not subtask:
            return False, "delegate requires a subtask description (arg)."

        raw_ws = getattr(ctx.env, "workspace_dir", None)
        if raw_ws is None:
            raw_ws = getattr(getattr(ctx.env, "dev_env", None), "workspace_dir", None)
        workspace_dir = raw_ws if isinstance(raw_ws, Path) else Path("/tmp/sasori-delegate-ws")
        # Scratch for sub-agent capsules sits beside the session, never in the workspace.
        scratch_root = (workspace_dir.parent / ".delegate") if isinstance(raw_ws, Path) else Path("/tmp/sasori-delegate-scratch")

        try:
            result = await run_subagent(
                parent=ctx.agent,
                graph_runner=self,
                subtask=subtask,
                workspace_dir=workspace_dir,
                scratch_root=scratch_root,
                max_steps=self.runtime_config.max_delegate_steps,
            )
        except Exception as exc:  # pragma: no cover - defensive boundary
            logger.exception("delegate failed subtask=%r", subtask[:120])
            return False, f"delegate error: {type(exc).__name__}: {str(exc)[:200]}"

        return result.ok, format_subagent_result(result)

    async def _sandbox_exec_node(
        self, state: SasoriGraphState, config: RunnableConfig
    ) -> dict[str, object]:
        ctx = _extract_step_ctx(config)
        agent = ctx.agent
        env = ctx.env
        messages = list(state.get("messages", []))
        last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        if last_ai is None or not last_ai.tool_calls:
            return {
                "last_action": "",
                "last_arg": "",
                "last_ok": False,
                "last_result": "No tool call available for execution.",
                "blocked_reason": "missing_tool_call",
            }

        tc = last_ai.tool_calls[0]
        raw_name = str(tc.get("name", ""))
        action = ctx.tool_name_map.get(raw_name, raw_name)
        tc_args = tc.get("args", {})
        arg = str(tc_args.get("arg", "")) if isinstance(tc_args, dict) else ""
        tc_id = str(tc.get("id") or f"call_{uuid4().hex[:12]}")

        if self.mcp_adapters and not ctx.mcp_tool_map:
            await self._discover_mcp_tools(ctx)
        mcp_adapter = ctx.mcp_tool_map.get(action)
        skill = ctx.skill_map.get(action)
        if action == "spawn_worker":
            goal = (
                str(tc_args.get("goal", "")).strip()
                if isinstance(tc_args, dict)
                else ""
            ) or arg.strip()
            reply_expected = (
                bool(tc_args.get("reply_expected", True))
                if isinstance(tc_args, dict)
                else True
            )
            if not goal:
                ok, result = False, "spawn_worker requires a goal."
            elif ctx.workers is not None:
                job = ctx.workers.spawn(
                    goal,
                    lambda: self._execute_delegate(ctx, goal),
                    reply_expected=reply_expected,
                )
                ok = True
                result = json.dumps(
                    {
                        "ok": True,
                        "job_id": job.job_id,
                        "status": job.status,
                        "goal": job.goal,
                    },
                    ensure_ascii=False,
                )
            else:
                ok, result = await self._execute_delegate(ctx, goal)
        elif action == "delegate":
            ok, result = await self._execute_delegate(ctx, arg)
        elif skill is not None:
            ok, result = await asyncio.to_thread(_execute_skill, skill, tc_args)
        elif mcp_adapter is not None:
            aexecute_fn = getattr(mcp_adapter, "aexecute", None)
            if callable(aexecute_fn):
                ok, result = await aexecute_fn(action, arg)
            else:
                ok, result = await asyncio.to_thread(mcp_adapter.execute, agent.agent_id, action, arg)
        else:
            raw_cwd = getattr(ctx.env, "workspace_dir", None)
            if raw_cwd is None:
                raw_cwd = getattr(getattr(ctx.env, "dev_env", None), "workspace_dir", None)
            puppet_cwd = raw_cwd if isinstance(raw_cwd, Path) else None
            native_res = await asyncio.to_thread(
                agent._run_native_tool, action, arg, cwd=puppet_cwd
            )
            if native_res is not None:
                ok, result = native_res
            else:
                ok, result = await asyncio.to_thread(env.execute, agent.agent_id, action, arg)

        tick_now = int(state.get("tick", 0) or 0)
        tc_path = str(tc_args.get("path", "")) if isinstance(tc_args, dict) else ""
        tc_content = str(tc_args.get("content", "")) if isinstance(tc_args, dict) else ""
        novelty = True
        if action == "set_will":
            novelty = False
        elif ok and action == "read_file" and (arg.strip() or tc_path.strip()):
            novelty = await asyncio.to_thread(
                agent.world_model.record_file_observation,
                (arg.strip() or tc_path.strip()),
                result,
                tick=tick_now,
            )
        elif ok and action in ("inspect_habitat", "list_files", "read_journal", "status"):
            novelty = await asyncio.to_thread(
                agent.world_model.record_view_observation,
                f"{action}:{arg.strip()}",
                result,
            )
        elif ok and action in ("write_file", "write_patch"):
            if tc_path.strip():
                # Typed skill write_file: path/content come from the args model.
                rel = tc_path.strip().lstrip("/")
                file_content = tc_content
            else:
                # Legacy env write_file/write_patch: arg is "path::content".
                path_part, _, content_part = arg.partition("::")
                rel = path_part.strip().lstrip("/")
                file_content = content_part
            if rel:
                raw_ws = getattr(ctx.env, "workspace_dir", None)
                if raw_ws is None:
                    raw_ws = getattr(getattr(ctx.env, "dev_env", None), "workspace_dir", None)
                if isinstance(raw_ws, Path) and (raw_ws / rel).is_file():
                    file_content = (raw_ws / rel).read_text(encoding="utf-8", errors="replace")
                await asyncio.to_thread(
                    agent.world_model.record_file_mutation,
                    rel,
                    file_content,
                    tick=tick_now,
                )

        await asyncio.to_thread(agent.world_model.record_intent_step, action, arg, ok)

        await asyncio.to_thread(
            ctx.agent.soul.observe_outcome,
            action,
            arg,
            ok,
            result,
            user_spoke=bool(ctx.agent.pending_user_message.strip()),
            novelty=novelty,
        )
        task_fam = _classify_task_family(
            action, ctx.obs.get("active_job") or ctx.obs.get("active_challenge")
        )
        completed_milestone = ok and action in (
            "submit_job",
            "complete_challenge",
            "create_puppet",
            "record_journal",
        )
        step_cost = float((ctx.usage_info or {}).get("cost_usd", 0.0) or 0.0)  # type: ignore[arg-type]
        await asyncio.to_thread(
            ctx.agent.umwelt.record_outcome,
            action=action,
            ok=ok,
            novelty=novelty,
            task_family=task_fam,
            completed_milestone=completed_milestone,
            step_cost_usd=step_cost,
        )

        # Hebbian reinforcement in ContextGraph between tool, file, and active task
        tool_nid = f"tool:{action}"
        agent.context_graph.upsert_node(tool_nid, "tool", action, pinned=True)
        if action in ("read_file", "write_file", "write_patch", "run_script") and arg.strip():
            rel_path = arg.partition("::")[0].strip().strip("\"'` ").lstrip("/")
            if rel_path:
                f_nid = f"file:{rel_path}"
                agent.context_graph.upsert_node(f_nid, "file", rel_path)
                agent.context_graph.reinforce_hebbian(
                    tool_nid, f_nid, ok=ok, relation="operated_on"
                )
        active_obj = ctx.obs.get("active_job") or ctx.obs.get("active_challenge")
        if isinstance(active_obj, dict) and active_obj.get("id"):
            t_nid = f"task:{active_obj['id']}"
            agent.context_graph.upsert_node(
                t_nid, "task", str(active_obj["id"]), summary=str(active_obj.get("title", ""))
            )
            agent.context_graph.reinforce_hebbian(
                tool_nid, t_nid, ok=ok, relation="applied_to"
            )
        await asyncio.to_thread(agent.context_graph.save)

        if "sleep_consolidated" in result or (
            action == "set_will" and ok and agent.umwelt.will.mode == "STILLNESS"
        ):
            summary_fact = agent.world_model.consolidation_summary()
            stillness_note = await asyncio.to_thread(
                agent.umwelt.consolidate_stillness, summary_fact
            )
            await asyncio.to_thread(agent.context_graph.prune_synapses)
            sleep_key = f"sleep_consolidation_t{tick_now}"
            sleep_episode = f"sleep_{tick_now}"
            # A fact may only derive from a trusted episode: record the episode
            # first, then derive the fact from it.
            await asyncio.to_thread(
                agent.core.memory.ingest_episode,
                sleep_episode,
                stillness_note,
                person=False,
                addressed=False,
            )
            await asyncio.to_thread(
                agent.core.memory.upsert_fact,
                sleep_key,
                stillness_note,
                episode_id=sleep_episode,
            )
            life_eng = getattr(ctx.env, "life", None)
            if life_eng is not None and hasattr(life_eng, "state"):
                life_eng.state.memories_stored += 1
                await asyncio.to_thread(life_eng.save)

        bounded_result = result[: self.runtime_config.tool_result_char_limit]

        if not ok:
            agent.failed_actions += 1
        if "exhausted" in result.lower() or "not enough energy" in result.lower():
            agent.exhausted_count += 1

        new_self_goal = state.get("self_goal", "").strip()
        goal_changed = bool(new_self_goal and new_self_goal != agent.self_goal)
        if goal_changed:
            if agent.self_goal:
                agent.completed_self_goals += 1
            agent.self_goal = new_self_goal

        thought = state.get("last_thought", "")
        say_text = state.get("say", "")
        agent.umwelt.record_investigation_step(action)
        if say_text:
            # An expressed conclusion ends the read-only investigation streak.
            agent.umwelt.clear_investigation_streak()
        agent.last_thought = thought
        agent.last_action = f"{action}({arg})" if arg else action
        agent.last_tool_result = f"{agent.last_action} -> {'ok' if ok else 'FAIL'}:\n{bounded_result[:1600]}"
        compact_res = " ".join(bounded_result.splitlines())[:140]
        agent.recent_actions = (
            agent.recent_actions + [f"{agent.last_action} -> {'ok' if ok else 'FAIL'}: {compact_res}"]
        )[-4:]
        if say_text:
            agent.recent_says = (agent.recent_says + [say_text])[-4:]

        ep_id = f"{env.domain}_{int(time.time() * 1000) % 1000000}_{uuid4().hex[:8]}"
        await agent.core.handle_perceived(
            PerceivedInput(
                episode_id=ep_id,
                text=f"[{agent.agent_id}] {action}({arg}) -> {bounded_result}",
                person=False,
                addressed=False,
                urgency=0.25 if ok else 0.7,
            )
        )
        if goal_changed:
            # A fact may only derive from a trusted episode; if this step's text
            # was flagged as injection, the episode was not trusted and upsert
            # would raise. Skip silently — self_goal persists via the state field.
            if await asyncio.to_thread(
                agent.core.memory.is_trusted_episode, ep_id
            ):
                await asyncio.to_thread(
                    agent.core.memory.upsert_fact, "self_goal", agent.self_goal, episode_id=ep_id
                )
        if not ok:
            await asyncio.to_thread(
                agent.core.memory.record_lesson,
                env.domain,
                f"Avoid failing {action}({arg}): {bounded_result[:400]}",
            )

        agent.pending_user_message = ""
        done = env.is_done()

        return {
            "messages": [
                ToolMessage(
                    content=bounded_result,
                    tool_call_id=tc_id,
                    name=action,
                    id=f"tool_{uuid4().hex[:12]}",
                )
            ],
            "last_action": action,
            "last_arg": arg,
            "last_ok": ok,
            "last_result": bounded_result,
            "done": done,
            "blocked_reason": "",
        }

    async def _reflect_and_tune(
        self, state: SasoriGraphState, config: RunnableConfig
    ) -> dict[str, object]:
        ctx = _extract_step_ctx(config)
        is_done = bool(state.get("done") or ctx.env.is_done())
        # Reflection (the critic) moved out of the actor into the parallel
        # CriticLoop; this node only propagates episode completion.
        return {"done": is_done}

    async def _telemetry_flush(
        self, state: SasoriGraphState, config: RunnableConfig
    ) -> dict[str, object]:
        ctx = _extract_step_ctx(config)
        thread_id = str(config.get("configurable", {}).get("thread_id", ""))
        channel = "world" if thread_id.startswith("world:") else "dev"
        action = state.get("last_action", "")
        mode = state.get("mode", "offline")
        logger.info(
            "graph_step trace_id=%s thread_id=%s action=%s mode=%s ok=%s done=%s",
            ctx.trace_id,
            thread_id,
            action,
            mode,
            state.get("last_ok", False),
            state.get("done", False),
        )
        self.telemetry.emit(
            "graph.step",
            {
                "trace_id": ctx.trace_id,
                "agent_id": state.get("agent_id", ctx.agent.agent_id),
                "domain": state.get("domain", ctx.env.domain),
                "thread_id": thread_id,
                "channel": channel,
                "tick": state.get("tick", 0),
                "action": action,
                "arg": state.get("last_arg", ""),
                "ok": state.get("last_ok", False),
                "mode": mode,
                "done": state.get("done", False),
                "blocked_reason": state.get("blocked_reason", ""),
            },
        )
        return {}

    async def step(
        self,
        agent: ProactiveAgent,
        env: Environment,
        *,
        thread_id: str,
        fallback_planner: FallbackPlanner | None = None,
        workers: WorkerDispatcher | None = None,
        inner_text: str = "",
        handoff_text: str = "",
    ) -> dict[str, object]:
        """Run one cognitive step through the 8-node LangGraph runtime."""
        graph = await self._ensure_graph()
        trace_id = uuid4().hex[:12]
        ctx = _StepContext(
            agent=agent,
            env=env,
            fallback_planner=fallback_planner or _default_fallback_planner,
            trace_id=trace_id,
            workers=workers,
            inner_text=inner_text,
            handoff_text=handoff_text,
        )
        config: RunnableConfig = {
            "configurable": {
                "thread_id": thread_id,
                "_ctx": ctx,
            }
        }
        final_state = await graph.ainvoke({}, config=config)
        return {
            "trace_id": trace_id,
            "agent_id": final_state.get("agent_id", agent.agent_id),
            "domain": final_state.get("domain", env.domain),
            "tick": final_state.get("tick", 0),
            "thought": final_state.get("last_thought", ""),
            "self_goal": final_state.get("self_goal", agent.self_goal),
            "drives": agent.drives.to_dict(),
            "soul": agent.soul.snapshot(),
            "umwelt": agent.umwelt.snapshot(),
            "context_graph": agent.context_graph.snapshot(),
            "say": final_state.get("say", ""),
            "action": final_state.get("last_action", ""),
            "arg": final_state.get("last_arg", ""),
            "ok": final_state.get("last_ok", False),
            "result": final_state.get("last_result", ""),
            "mode": final_state.get("mode", "offline"),
            "done": final_state.get("done", False),
            "blocked_reason": final_state.get("blocked_reason", ""),
            "pinned_invariants": final_state.get("pinned_invariants", []),
            "compacted_summary": final_state.get("compacted_summary", ""),
            "usage": ctx.usage_info,
            "reflection": ctx.reflection_result,
        }

    async def get_thread_state(self, thread_id: str) -> dict[str, object] | None:
        """Return the latest checkpointed state dictionary for thread_id, or None."""
        graph = await self._ensure_graph()
        snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
        if snapshot is None or not snapshot.values:
            return None
        return dict(snapshot.values)

    async def aclose(self) -> None:
        """Close any open AsyncSqliteSaver connection/exit stack."""
        async with self._init_lock:
            if self._exit_stack is not None:
                await self._exit_stack.aclose()
                self._exit_stack = None
            self._checkpointer = None
            self._graph = None
