"""Wave 2 and Wave 3 production-readiness tests: persistent MCP, pgvector, metrics, logging, and Docker/CI."""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sasori.core.ports import MemoryPort, StateStorePort
from sasori.core.proactive import ProactiveAgent
from sasori.runtime.cluster import (
    PgVectorMemoryAdapter,
    PostgresStateStore,
    compute_embedding,
)
from sasori.runtime.fastapi_app import create_fastapi_app
from sasori.runtime.graph import LangGraphAgentRunner
from sasori.runtime.mcp_adapter import McpToolAdapter
from sasori.runtime.observability import JsonLogFormatter
from sasori.sandbox.dev_sandbox import DevSandboxRunner


@pytest.mark.asyncio
async def test_persistent_mcp_session_and_langgraph_mcp_wiring(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """McpToolAdapter reuses a persistent stdio session and wires into LangGraphAgentRunner."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-should-not-leak")
    adapter = McpToolAdapter(sys.executable, ["-m", "sasori.runtime.mcp_sandbox_server"])

    def _echo_planner(
        _obs: dict[str, object],
        _agent: ProactiveAgent,
    ) -> tuple[str, str, str]:
        return ("echo", "sandbox_echo", "hello-graph")

    async with adapter:
        tools = await adapter.alist_tools()
        tool_names = {tool["name"] for tool in tools}
        assert "sandbox_echo" in tool_names
        assert "sandbox_check_env" in tool_names

        ok_echo, out_echo = await adapter.aexecute("sandbox_echo", "wave2")
        assert ok_echo is True
        assert "echo:wave2" in out_echo

        ok_env, out_env = await adapter.aexecute("sandbox_check_env", "OPENROUTER_API_KEY")
        assert ok_env is True
        assert out_env.strip() == "MISSING"

        runner = LangGraphAgentRunner(mcp_adapters=[adapter])
        dev = DevSandboxRunner(tmp_path, use_openrouter=False, scenario_id="free_life")
        try:
            dev.env.tick += 1
            res = await runner.step(
                dev.agent,
                dev.env,
                thread_id="wave2:mcp-wiring",
                fallback_planner=_echo_planner,
            )
            assert res["ok"] is True
            assert "echo:hello-graph" in str(res["result"])
        finally:
            await runner.aclose()
            dev.close()


def test_pgvector_embedding_and_cluster_pool_shape() -> None:
    """compute_embedding returns a normalized 64-float vector and cluster adapters init lazily."""
    vec = compute_embedding("hello sasori")
    assert len(vec) == 64
    assert all(isinstance(x, float) for x in vec)
    norm_sq = sum(x * x for x in vec)
    assert abs(norm_sq - 1.0) < 1e-5

    dsn = "postgresql://u:p@localhost:5432/db"
    store = PostgresStateStore(dsn)
    memory = PgVectorMemoryAdapter(dsn)

    assert isinstance(store, StateStorePort)
    assert isinstance(memory, MemoryPort)


def test_prometheus_metrics_and_json_logging_endpoints(tmp_path: Path) -> None:
    """/metrics exposes Prometheus counters after /api/brain/tick and JsonLogFormatter emits JSON."""
    app = create_fastapi_app(tmp_path, use_openrouter=False)
    with TestClient(app) as client:
        r_tick = client.post("/api/brain/tick", json={"session_id": "metrics-test", "force": True})
        assert r_tick.status_code == 200

        r_metrics = client.get("/metrics")
        assert r_metrics.status_code == 200
        assert "sasori_brain_ticks_total" in r_metrics.text

    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="sasori.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="structured log check",
        args=(),
        exc_info=None,
    )
    formatted = formatter.format(record)
    payload = json.loads(formatted)
    assert isinstance(payload, dict)
    assert payload["msg"] == "structured log check"
    assert payload["level"] == "INFO"


def test_dockerfiles_have_healthcheck_and_pinned_deps_and_ci_exists() -> None:
    """Dockerfiles reference requirements.txt and keep HEALTHCHECK; sasori-ci.yml exists."""
    repo_root = Path(__file__).resolve().parents[2]
    docker_dir = repo_root / "docker"
    if not docker_dir.is_dir():
        pytest.skip("docker/ directory is not mounted in this environment")

    for filename in ("sasori.Dockerfile", "sasori-sandbox.Dockerfile"):
        dockerfile = docker_dir / filename
        assert dockerfile.is_file(), f"Missing {dockerfile}"
        content = dockerfile.read_text(encoding="utf-8")
        assert "HEALTHCHECK" in content, f"{filename} missing HEALTHCHECK"
        assert "requirements.txt" in content, f"{filename} must install from requirements.txt"

    req = repo_root / "sasori" / "requirements.txt"
    assert req.is_file(), "Missing sasori/requirements.txt"
    assert "==" in req.read_text(encoding="utf-8"), "requirements.txt missing pinned dependencies (==)"

    ci_workflow = repo_root / ".github" / "workflows" / "sasori-ci.yml"
    assert ci_workflow.is_file(), f"Missing {ci_workflow}"
