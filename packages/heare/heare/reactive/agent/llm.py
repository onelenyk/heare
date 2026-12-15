"""Chat completions over raw HTTP, from whichever provider is selected.

Constraints: stdlib + httpx only. No openai sdk. The provider registry
(``src.agent.llm.providers``) is stdlib-only itself, so it can be
imported here — the copied DeepSeek constants this file used to keep
were a workaround for a pipecat dependency that no longer exists.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, AsyncIterator

import httpx

from heare.reactive.agent.tokens import Cleaner
from heare.wire import routed

logger = logging.getLogger("heare.reactive.agent.llm")


@dataclass(frozen=True)
class LLMConfig:
    """Everything needed to open a chat-completions stream. Frozen: a
    resolved config must not be mutated after the fact."""

    base_url: str
    api_key: str
    model: str
    provider: str = "deepseek"
    api_style: str = "openai"


def provider_chain(settings: object, provider: str | None = None) -> list[str]:
    """Provider names that have a key, the chosen one first."""
    from heare.providers import PROVIDERS

    wanted = (provider or getattr(settings, "llm_provider", "") or "deepseek").lower()
    names = [wanted] + [name for name in PROVIDERS if name != wanted]
    available = [
        name for name in names
        if (cfg := PROVIDERS.get(name)) is not None
        and getattr(settings, cfg.api_key_attr, None)
    ]
    return available or [wanted]


def role_llm(settings: object, role: str) -> tuple[str | None, str | None]:
    """A role's own provider and model; empty follows the conversation's."""
    provider = str(getattr(settings, f"{role}_provider", "") or "").strip() or None
    model = str(getattr(settings, f"{role}_model", "") or "").strip() or None
    return provider, model


def _allowed_model(cfg: object, model: str | None) -> str | None:
    """A model the provider admits; an unknown name is refused loudly."""
    if not model:
        return None
    allowed = getattr(cfg, "model_whitelist", ())
    if allowed and model not in allowed:
        logger.warning(
            "model %s is not allowed for %s; using its default",
            model, getattr(cfg, "key", "?"),
        )
        return None
    return model


def resolve_llm(settings: object, provider: str | None = None,
                model: str | None = None) -> LLMConfig:
    """The provider you chose — or the nearest one that can actually answer.

    The dashboard has offered a provider and model switch since long
    before this engine existed, and until now it changed nothing: the base
    URL and the model were two constants at the top of this file. Choosing
    was theatre, and the only way to find that out was to notice the reply
    still sounded like DeepSeek.

    A chosen provider with no key falls back to one that has, loudly. The
    alternative is a voice assistant that goes mute because of a dropdown,
    and the dashboard already shows which providers are configured.
    """
    from heare.providers import PROVIDERS

    wanted = (provider or getattr(settings, "llm_provider", "") or "deepseek").lower()
    for name in [wanted] + [k for k in PROVIDERS if k != wanted]:
        cfg = PROVIDERS.get(name)
        if cfg is None:
            continue
        api_key = getattr(settings, cfg.api_key_attr, None)
        if not api_key:
            continue
        if name != wanted:
            logger.warning(
                "resolve_llm: %s has no key — falling back to %s", wanted, name
            )
        configured = _allowed_model(
            cfg, getattr(settings, f"{name}_model", "") or cfg.default_model)
        chosen = (_allowed_model(cfg, model) if name == wanted else None)
        return LLMConfig(
            base_url=getattr(settings, f"{name}_base_url", "") or cfg.base_url,
            api_key=api_key,
            model=chosen or configured or cfg.default_model,
            provider=name,
            api_style=cfg.api_style,
        )
    raise RuntimeError(
        "resolve_llm: no provider has an API key — set one of "
        + ", ".join(c.api_key_env for c in PROVIDERS.values())
    )


def estimate_cost(cfg: LLMConfig, input_tokens: int, output_tokens: int) -> float | None:
    """The price-table cost when the provider did not state its own."""
    from heare.providers import PROVIDERS

    provider = PROVIDERS.get(cfg.provider)
    if provider is None:
        return None
    for model, price_in, price_out in provider.pricing:
        if model == cfg.model:
            return (max(0, input_tokens) * price_in
                    + max(0, output_tokens) * price_out) / 1_000_000.0
    return None


def _reported_cost(usage: dict[str, Any]) -> float | None:
    """The dollars the provider says it charged, or None if it did not say.

    OpenRouter puts a ``cost`` (in USD) on the usage payload when the
    request asked for it. Nobody else does, and a provider that stays
    silent must not be read as having charged nothing — that conflation
    is the whole bug this exists to end.

    A cost of exactly 0.0 is a real answer (a free model), so the check
    is for presence and not for truthiness.
    """
    raw = usage.get("cost")
    if raw is None:
        return None
    try:
        cost = float(raw)
    except (TypeError, ValueError):
        logger.debug("usage.cost was not a number: %.60r", raw)
        return None
    # A negative bill is a provider bug, not a refund. Refuse it rather
    # than let it subtract from the day's total.
    return cost if cost >= 0.0 else None


async def stream_chat_events(
    messages: list[dict],
    cfg: LLMConfig,
    *,
    tools: list[dict] | None = None,
    client: httpx.AsyncClient | None = None,
    temperature: float = 0.7,
    timeout: float = 60.0,
) -> AsyncIterator[dict]:
    """One stream of events, whichever protocol the provider speaks.

    Both branches yield the same three shapes — ``delta``, ``tool_call``,
    ``usage`` — so nothing downstream knows or cares who answered. That is
    the whole point of putting the fork here: the conductor, the sentence
    splitter and the usage ledger were written against OpenAI's wire format
    by accident of which provider came first, not by choice.
    """
    if cfg.api_style == "anthropic":
        stream = _anthropic_events(
            messages, cfg, tools=tools, client=client,
            temperature=temperature, timeout=timeout,
        )
    else:
        stream = _openai_events(
            messages, cfg, tools=tools, client=client,
            temperature=temperature, timeout=timeout,
        )
    # What a model writes on the content channel is shown and spoken, so a
    # control token it invents there never reaches the person (16 November).
    cleaner = Cleaner()
    async for event in stream:
        if event["type"] == "delta":
            safe = cleaner.feed(event["text"])
            if safe:
                yield {"type": "delta", "text": safe}
            continue
        # Before a call or a usage line: a held opener is text, not a token.
        tail = cleaner.flush()
        if tail:
            yield {"type": "delta", "text": tail}
        yield event
    tail = cleaner.flush()
    if tail:
        yield {"type": "delta", "text": tail}


async def _openai_events(
    messages: list[dict],
    cfg: LLMConfig,
    *,
    tools: list[dict] | None = None,
    client: httpx.AsyncClient | None = None,
    temperature: float = 0.7,
    timeout: float = 60.0,
) -> AsyncIterator[dict]:
    """POST {base_url}/chat/completions with stream=true; yield
    {"type": "delta", "text": str} for each content delta as it
    arrives, then (after the stream ends) one {"type": "tool_call",
    "id": str, "name": str, "arguments": str} per completed tool
    call, in index order. `arguments` is the raw accumulated JSON
    string — the caller parses it.

    OpenAI-compatible SSE: lines 'data: {json}', terminator
    'data: [DONE]'. Empty/None content deltas are skipped.
    choices[0].delta.tool_calls fragments are accumulated by their
    "index": the id and function name typically arrive on the first
    fragment for that index, and function.arguments chunks are
    concatenated across fragments in the order received. Content
    deltas may be interleaved with tool-call fragments.

    When `tools` is None the request omits the "tools" field
    entirely. Caller's client is used and not closed; otherwise one
    is created per call. Non-2xx raises httpx.HTTPStatusError before
    any yield."""
    url = f"{cfg.base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {cfg.api_key}",
        "Content-Type": "application/json",
        **routed(cfg.base_url),
    }
    payload: dict[str, Any] = {
        "model": cfg.model,
        "messages": messages,
        "stream": True,
        "temperature": temperature,
        # The final SSE chunk then carries prompt/completion token
        # counts — without it every LLM call is invisible to the
        # usage_events accounting (the daemon's worker had exactly
        # this hole).
        "stream_options": {"include_usage": True},
    }
    # OpenRouter will state what the completion actually cost, but only
    # if asked. Worth asking: every other provider leaves the ledger
    # multiplying token counts by a table copied off a pricing page,
    # and that table is wrong the day the page changes — which is how
    # this assistant came to report $0.0000 across 1077 calls while it
    # spent its balance down to minus one cent.
    if cfg.provider == "openrouter":
        payload["usage"] = {"include": True}
    if tools is not None:
        payload["tools"] = tools

    owns_client = client is None
    http_client = client if client is not None else httpx.AsyncClient(timeout=timeout)
    tool_calls: dict[int, dict[str, Any]] = {}
    usage: dict[str, Any] | None = None
    try:
        async with http_client.stream(
            "POST", url, json=payload, headers=headers
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line or not line.startswith("data: "):
                    continue
                data = line[len("data: ") :].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if chunk.get("usage"):
                    usage = {
                        "type": "usage",
                        "model": chunk.get("model") or cfg.model,
                        "provider": cfg.provider,
                        "input_tokens": chunk["usage"].get("prompt_tokens", 0),
                        "output_tokens": chunk["usage"].get(
                            "completion_tokens", 0
                        ),
                        # None unless the provider costed it itself.
                        # Absent and zero are different answers here, so
                        # this stays None rather than falling to 0.0.
                        "cost_usd": _reported_cost(chunk["usage"]),
                    }
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                if reasoning:
                    yield {"type": "thinking", "text": reasoning}
                content = delta.get("content")
                if content:
                    yield {"type": "delta", "text": content}
                for frag in delta.get("tool_calls") or []:
                    idx = frag.get("index", 0)
                    entry = tool_calls.setdefault(
                        idx, {"id": None, "name": None, "arguments": ""}
                    )
                    if frag.get("id"):
                        entry["id"] = frag["id"]
                    func = frag.get("function") or {}
                    if func.get("name"):
                        entry["name"] = func["name"]
                    if func.get("arguments"):
                        entry["arguments"] += func["arguments"]
        for idx in sorted(tool_calls):
            entry = tool_calls[idx]
            yield {
                "type": "tool_call",
                "id": entry["id"],
                "name": entry["name"],
                "arguments": entry["arguments"],
            }
        if usage is not None:
            yield usage
    finally:
        if owns_client:
            await http_client.aclose()


def _tool_input(arguments: object) -> dict:
    """A call's arguments as Anthropic wants them: a mapping, not the JSON
    string OpenAI carries on the wire."""
    if isinstance(arguments, dict):
        return arguments
    try:
        parsed = json.loads(arguments or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _to_anthropic(
    messages: list[dict], tools: list[dict] | None
) -> tuple[str, list[dict], list[dict] | None]:
    """Translate an OpenAI-shaped conversation into Anthropic's.

    Three differences:

    * the system prompt is a top-level field, not a message;
    * consecutive same-role turns are illegal, so they are joined — text
      into text, and tool results into the user turn that answers them;
    * a tool's JSON Schema is ``input_schema``, not ``function.parameters``,
      and a call's arguments arrive as ``input``, not a JSON string.

    Tool results are carried across: a read-only call becomes an assistant
    ``tool_use`` block and a user ``tool_result``, so the model sees what
    it found on its follow-up turn.
    """
    system_parts: list[str] = []
    turns: list[dict] = []
    for message in messages:
        role = message.get("role")
        content = message.get("content") or ""
        if role == "system":
            system_parts.append(str(content))
            continue
        if role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": message.get("tool_call_id", ""),
                "content": str(content),
            }
            last = turns[-1] if turns else None
            if last is not None and last["role"] == "user" and isinstance(
                last["content"], list
            ):
                last["content"].append(block)
            else:
                turns.append({"role": "user", "content": [block]})
            continue
        if role == "assistant" and message.get("tool_calls"):
            blocks: list[dict] = []
            if content:
                blocks.append({"type": "text", "text": str(content)})
            for call in message["tool_calls"]:
                function = call.get("function") or {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": call.get("id", ""),
                        "name": function.get("name", ""),
                        "input": _tool_input(function.get("arguments")),
                    }
                )
            turns.append({"role": "assistant", "content": blocks})
            continue
        if role not in ("user", "assistant") or not content:
            continue
        last = turns[-1] if turns else None
        if last is not None and last["role"] == role:
            if isinstance(last["content"], list):
                last["content"].append({"type": "text", "text": str(content)})
            else:
                last["content"] += "\n\n" + str(content)
        else:
            turns.append({"role": role, "content": str(content)})

    declared = None
    if tools is not None:
        declared = []
        for tool in tools:
            function = tool.get("function") or tool
            declared.append(
                {
                    "name": function.get("name", ""),
                    "description": function.get("description", ""),
                    "input_schema": function.get("parameters")
                    or {"type": "object", "properties": {}},
                }
            )
    return "\n\n".join(system_parts), turns, declared


async def _anthropic_events(
    messages: list[dict],
    cfg: LLMConfig,
    *,
    tools: list[dict] | None = None,
    client: httpx.AsyncClient | None = None,
    temperature: float = 0.7,
    timeout: float = 60.0,
    max_tokens: int = 1024,
) -> AsyncIterator[dict]:
    """POST {base_url}/v1/messages with stream=true, yielding the same
    events as the OpenAI branch.

    Written against Anthropic's published event stream and covered by
    fixtures rather than by a live call: the one provider here that speaks
    it, Z.AI, has no key on this machine. The shapes are exercised; the
    handshake is not.

    ``max_tokens`` is required by the protocol and has no default there.
    1024 is generous for something whose replies are spoken aloud.
    """
    system, turns, declared = _to_anthropic(messages, tools)
    url = f"{cfg.base_url.rstrip('/')}/v1/messages"
    headers = {
        "x-api-key": cfg.api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "model": cfg.model,
        "messages": turns,
        "stream": True,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if system:
        cache_control = next(
            (
                m.get("cache_control")
                for m in messages
                if m.get("role") == "system" and m.get("cache_control")
            ),
            None,
        )
        if isinstance(cache_control, dict):
            payload["system"] = [
                {"type": "text", "text": system, "cache_control": cache_control}
            ]
        else:
            payload["system"] = system
    if declared is not None:
        payload["tools"] = declared

    owns_client = client is None
    http_client = client if client is not None else httpx.AsyncClient(timeout=timeout)
    blocks: dict[int, dict[str, Any]] = {}
    input_tokens = 0
    output_tokens = 0
    model = cfg.model
    try:
        async with http_client.stream(
            "POST", url, json=payload, headers=headers
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.startswith("data: "):
                    continue
                try:
                    chunk = json.loads(line[len("data: ") :].strip())
                except json.JSONDecodeError:
                    continue
                kind = chunk.get("type")
                if kind == "message_start":
                    message = chunk.get("message") or {}
                    model = message.get("model") or model
                    input_tokens = (message.get("usage") or {}).get(
                        "input_tokens", 0
                    )
                elif kind == "content_block_start":
                    block = chunk.get("content_block") or {}
                    if block.get("type") == "tool_use":
                        blocks[chunk.get("index", 0)] = {
                            "id": block.get("id"),
                            "name": block.get("name"),
                            "arguments": "",
                        }
                elif kind == "content_block_delta":
                    delta = chunk.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        yield {"type": "delta", "text": delta["text"]}
                    elif delta.get("type") == "thinking_delta" and delta.get("thinking"):
                        yield {"type": "thinking", "text": delta["thinking"]}
                    elif delta.get("type") == "input_json_delta":
                        entry = blocks.get(chunk.get("index", 0))
                        if entry is not None:
                            entry["arguments"] += delta.get("partial_json", "")
                elif kind == "message_delta":
                    output_tokens = (chunk.get("usage") or {}).get(
                        "output_tokens", output_tokens
                    )
        for index in sorted(blocks):
            entry = blocks[index]
            # An empty tool_use carries no arguments at all; the caller
            # parses this string, and "" is not JSON.
            yield {
                "type": "tool_call",
                "id": entry["id"],
                "name": entry["name"],
                "arguments": entry["arguments"] or "{}",
            }
        if input_tokens or output_tokens:
            yield {
                "type": "usage",
                "model": model,
                "provider": cfg.provider,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cost_usd": None,
            }
    finally:
        if owns_client:
            await http_client.aclose()


async def stream_chat(
    messages: list[dict],
    cfg: LLMConfig,
    *,
    client: httpx.AsyncClient | None = None,
    temperature: float = 0.7,
    timeout: float = 60.0,
) -> AsyncIterator[str]:
    """POST {base_url}/chat/completions with stream=true; yield content
    deltas as they arrive. Thin wrapper over stream_chat_events that
    filters to "delta" events and yields their text — behaviour and
    signature unchanged from before tool-call support was added."""
    async for event in stream_chat_events(
        messages,
        cfg,
        tools=None,
        client=client,
        temperature=temperature,
        timeout=timeout,
    ):
        if event["type"] == "delta":
            yield event["text"]
