"""Phase 3 & Phase 4 tests for MCP tool adapter, CAS guard, cluster adapters, and arq worker."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from sasori.core.ports import (
    MemoryPort,
    StateStorePort,
    TelemetryPort,
    ToolPort,
)
from sasori.runtime.cluster import (
    LangfuseTelemetryAdapter,
    PgVectorMemoryAdapter,
    PostgresStateStore,
    RedisEnvLock,
    RuntimeProfileConfig,
)
from sasori.runtime.mcp_adapter import (
    EnvVersionGuard,
    McpToolAdapter,
    sanitize_env,
)
from sasori.runtime.worker import WorkerSettings


@pytest.mark.asyncio
async def test_mcp_tool_adapter_real_stdio_server_and_zero_cred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """McpToolAdapter connects to stdio MCP server and scrubs parent credentials."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-secret-test-123")

    sanitized = sanitize_env({"PATH": "/usr/bin", "OPENROUTER_API_KEY": "sk-secret-test-123"})
    assert "OPENROUTER_API_KEY" not in sanitized

    adapter = McpToolAdapter(sys.executable, ["-m", "sasori.runtime.mcp_sandbox_server"])
    assert isinstance(adapter, ToolPort)

    tools = await adapter.alist_tools()
    tool_names = {tool["name"] if isinstance(tool, dict) else str(tool) for tool in tools}
    assert {"sandbox_echo", "sandbox_check_env"} <= tool_names

    ok, out = await adapter.aexecute("sandbox_echo", "hello")
    assert ok is True
    assert "echo:hello" in out

    ok2, out2 = await adapter.aexecute("sandbox_check_env", "OPENROUTER_API_KEY")
    assert ok2 is True
    assert "MISSING" in out2


def test_env_version_cas_guard() -> None:
    """EnvVersionGuard enforces compare-and-swap version increments per room."""
    guard = EnvVersionGuard()

    ok1, v1 = guard.acquire_or_bump("room1", 0)
    assert (ok1, v1) == (True, 1)

    ok_stale, v_cur = guard.acquire_or_bump("room1", 0)
    assert (ok_stale, v_cur) == (False, 1)

    ok2, v2 = guard.acquire_or_bump("room1", 1)
    assert (ok2, v2) == (True, 2)


def test_cluster_adapters_satisfy_ports_and_langfuse_noop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cluster adapters satisfy core ports, Langfuse no-ops cleanly, and profile loads."""
    dsn = "postgresql://user:pass@localhost:5432/sasori"
    state_store = PostgresStateStore(dsn)
    memory_adapter = PgVectorMemoryAdapter(dsn)
    telemetry = LangfuseTelemetryAdapter()

    assert isinstance(state_store, StateStorePort)
    assert isinstance(memory_adapter, MemoryPort)
    assert isinstance(telemetry, TelemetryPort)
    assert RedisEnvLock is not None

    telemetry.emit("test.event", {"ok": True})
    telemetry.record_score("t1", "score", 1.0)

    monkeypatch.setenv("SASORI_PROFILE", "cluster")
    config = RuntimeProfileConfig.from_env()
    assert config.profile == "cluster"


def test_arq_worker_settings_and_compose_yaml() -> None:
    """WorkerSettings registers arq functions and cluster compose file defines core services."""
    assert len(WorkerSettings.functions) >= 1

    root = Path(__file__).resolve().parents[2]
    compose_path = root / "docker" / "sasori-cluster.compose.yml"
    if not compose_path.exists():
        compose_path = Path(__file__).resolve().parents[1] / "runtime" / "sasori-cluster.compose.yml"
    assert compose_path.exists()

    compose_text = compose_path.read_text(encoding="utf-8")
    for expected in ("pgvector", "redis", "sasori-api", "sasori-worker"):
        assert expected in compose_text
