"""MCP stdio client adapter implementing ToolPort with sanitized env and CAS guard."""

from __future__ import annotations

import asyncio
import fnmatch
import json
import os
import threading
from collections.abc import Coroutine
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack
from types import TracebackType
from typing import Self, TypeVar

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.shared.exceptions import MCPError

from sasori.core.ports import ToolPort

_T = TypeVar("_T")

_BLOCKED_ENV_PATTERNS = (
    "*_KEY",
    "*_SECRET*",
    "*_TOKEN*",
    "*_DSN",
    "REDIS_URL",
    "LD_PRELOAD",
    "PYTHONPATH",
)


def _is_blocked_env_key(key: str) -> bool:
    upper = key.upper()
    return any(fnmatch.fnmatchcase(upper, pattern) for pattern in _BLOCKED_ENV_PATTERNS)


def sanitize_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Build a minimal subprocess environment without inheriting host secrets."""
    env: dict[str, str] = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    if extra:
        for key, value in extra.items():
            if not _is_blocked_env_key(key):
                env[key] = value
    return env


class EnvVersionGuard:
    """Thread-safe optimistic CAS version tracker for sandbox environments."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._versions: dict[str, int] = {}

    def current(self, env_id: str) -> int:
        """Return the current version for env_id (0 if not yet initialized)."""
        with self._lock:
            return self._versions.get(env_id, 0)

    def acquire_or_bump(self, env_id: str, expected_version: int) -> tuple[bool, int]:
        """Atomically bump env_id if its current version matches expected_version."""
        with self._lock:
            cur = self._versions.get(env_id, 0)
            if cur != expected_version:
                return False, cur
            next_version = cur + 1
            self._versions[env_id] = next_version
            return True, next_version


def _run_sync(coro: Coroutine[object, object, _T]) -> _T:
    """Execute an async coroutine synchronously, even if an event loop is running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _extract_tool_schema(tool: object) -> dict[str, object]:
    raw_schema = getattr(tool, "input_schema", None)
    if raw_schema is None:
        raw_schema = getattr(tool, "inputSchema", {})
    return raw_schema if isinstance(raw_schema, dict) else {}


class McpToolAdapter(ToolPort):
    """ToolPort adapter communicating with an MCP server over stdio."""

    def __init__(
        self,
        command: str,
        args: list[str],
        *,
        extra_env: dict[str, str] | None = None,
        timeout_s: float = 10.0,
    ) -> None:
        self.command = command
        self.args = list(args)
        self.extra_env = dict(extra_env) if extra_env is not None else None
        self.timeout_s = timeout_s
        self._cached_schemas: dict[str, dict[str, object]] | None = None
        self._session: ClientSession | None = None
        self._exit_stack: AsyncExitStack | None = None
        self._lock = asyncio.Lock()

    def _server_params(self) -> StdioServerParameters:
        return StdioServerParameters(
            command=self.command,
            args=self.args,
            env=sanitize_env(self.extra_env),
        )

    async def open(self) -> None:
        """Open and initialize a persistent stdio ClientSession."""
        async with self._lock:
            if self._session is not None:
                return
            stack = AsyncExitStack()
            try:
                read_stream, write_stream = await stack.enter_async_context(
                    stdio_client(self._server_params())
                )
                session = await stack.enter_async_context(
                    ClientSession(read_stream, write_stream)
                )
                await session.initialize()
                tools_result = await session.list_tools()
                self._cached_schemas = {
                    tool.name: _extract_tool_schema(tool)
                    for tool in tools_result.tools
                }
            except BaseException:
                await stack.aclose()
                raise
            self._exit_stack = stack
            self._session = session

    async def aclose(self) -> None:
        """Close the persistent ClientSession and its underlying transport."""
        async with self._lock:
            stack = self._exit_stack
            self._session = None
            self._exit_stack = None
            self._cached_schemas = None
        if stack is not None:
            await stack.aclose()

    async def __aenter__(self) -> Self:
        await self.open()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def alist_tools(self) -> list[dict[str, str]]:
        """Discover available tools from the stdio MCP server."""

        async def _list_on(session: ClientSession) -> list[dict[str, str]]:
            result = await session.list_tools()
            self._cached_schemas = {
                tool.name: _extract_tool_schema(tool) for tool in result.tools
            }
            return [
                {"name": tool.name, "description": tool.description or ""}
                for tool in result.tools
            ]

        async def _discover() -> list[dict[str, str]]:
            if self._session is not None:
                return await _list_on(self._session)
            async with AsyncExitStack() as stack:
                read_stream, write_stream = await stack.enter_async_context(
                    stdio_client(self._server_params())
                )
                session = await stack.enter_async_context(
                    ClientSession(read_stream, write_stream)
                )
                await session.initialize()
                return await _list_on(session)

        return await asyncio.wait_for(_discover(), timeout=self.timeout_s)

    def list_tools(self, agent_id: str) -> list[dict[str, str]]:
        """Synchronous ToolPort wrapper around alist_tools."""
        _ = agent_id
        return _run_sync(self.alist_tools())

    async def _resolve_arguments(
        self,
        session: ClientSession,
        action: str,
        arg: str,
    ) -> dict[str, object]:
        stripped = arg.strip()
        if stripped.startswith("{"):
            parsed = json.loads(stripped)
            if not isinstance(parsed, dict):
                raise ValueError("JSON tool argument must be an object")
            return parsed

        if self._cached_schemas is None:
            tools_result = await session.list_tools()
            self._cached_schemas = {
                tool.name: _extract_tool_schema(tool) for tool in tools_result.tools
            }
        schema = self._cached_schemas.get(action, {})

        properties = schema.get("properties")
        required = schema.get("required")
        first_prop = (
            next(iter(properties))
            if isinstance(properties, dict) and properties
            else None
        )

        if arg == "":
            if isinstance(required, list) and required:
                return {str(required[0]): ""}
            return {}

        if first_prop is not None:
            return {str(first_prop): arg}
        return {"text": arg}

    async def aexecute(self, action: str, arg: str = "") -> tuple[bool, str]:
        """Execute an MCP tool over stdio and return (ok, output)."""

        async def _call_on(session: ClientSession) -> object:
            arguments = await self._resolve_arguments(session, action, arg)
            return await session.call_tool(action, arguments=arguments)

        async def _run() -> object:
            if self._session is not None:
                return await _call_on(self._session)
            async with AsyncExitStack() as stack:
                read_stream, write_stream = await stack.enter_async_context(
                    stdio_client(self._server_params())
                )
                session = await stack.enter_async_context(
                    ClientSession(read_stream, write_stream)
                )
                await session.initialize()
                return await _call_on(session)

        try:
            result = await asyncio.wait_for(_run(), timeout=self.timeout_s)
        except (OSError, ValueError, RuntimeError, TimeoutError, MCPError) as exc:
            return False, str(exc)

        parts: list[str] = []
        for item in getattr(result, "content", []) or []:
            text = getattr(item, "text", None)
            parts.append(text if isinstance(text, str) else str(item))

        is_error = bool(
            getattr(result, "is_error", False) or getattr(result, "isError", False)
        )
        return (not is_error), "\n".join(parts)

    def execute(self, agent_id: str, action: str, arg: str = "") -> tuple[bool, str]:
        """Synchronous ToolPort wrapper around aexecute."""
        _ = agent_id
        return _run_sync(self.aexecute(action, arg))
