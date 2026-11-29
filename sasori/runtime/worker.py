"""ARQ background worker for executing Sasori agent step jobs."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import ClassVar

from arq.connections import RedisSettings

from sasori.runtime.cluster import (
    LangfuseTelemetryAdapter,
    RedisEnvLock,
    RuntimeProfileConfig,
)
from sasori.runtime.graph import LangGraphAgentRunner
from sasori.sandbox.dev_sandbox import DevSandboxRunner, _offline_dev_planner


def _snapshot_workspace(workspace_dir: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for path in workspace_dir.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts:
            files[str(path.relative_to(workspace_dir))] = path.read_bytes()
    return files


def _restore_episode_state(
    dev_runner: DevSandboxRunner,
    workspace_dir: Path,
    saved_state: dict[str, object],
    saved_files: dict[str, bytes],
) -> None:
    for rel, data in saved_files.items():
        target = workspace_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    env = dev_runner.env
    raw_tick = saved_state.get("tick", 0)
    env.tick = int(raw_tick) if isinstance(raw_tick, (int, float, str)) else 0
    env.tests_passed = bool(saved_state.get("tests_passed", False))
    env.tests_stale = bool(saved_state.get("tests_stale", True))
    env.last_test_output = str(saved_state.get("last_test_output", "Tests not run yet."))
    env.last_event = str(saved_state.get("last_event", "Sandbox initialized."))
    raw_files_read = saved_state.get("files_read", [])
    env.files_read = (
        {str(x) for x in raw_files_read} if isinstance(raw_files_read, list) else set()
    )
    raw_patches = saved_state.get("patches_applied", 0)
    env.patches_applied = int(raw_patches) if isinstance(raw_patches, (int, float, str)) else 0
    raw_failed = saved_state.get("failed_actions", 0)
    env.failed_actions = int(raw_failed) if isinstance(raw_failed, (int, float, str)) else 0


async def run_agent_step_job(
    ctx: dict[str, object],
    *,
    thread_id: str,
    scenario_id: str = "discount_bug",
    reset: bool = False,
) -> dict[str, object]:
    """Execute one Sasori LangGraph agent step inside an ARQ worker."""
    _ = ctx
    cfg = RuntimeProfileConfig.from_env()
    telemetry = LangfuseTelemetryAdapter(
        public_key=cfg.langfuse_public_key,
        secret_key=cfg.langfuse_secret_key,
        host=cfg.langfuse_host,
    )

    lock: RedisEnvLock | None = RedisEnvLock(cfg.redis_url) if cfg.redis_url else None
    lock_token: str | None = None
    if lock is not None:
        lock_token = await asyncio.to_thread(lock.acquire, thread_id)
        if lock_token is None:
            return {
                "ok": False,
                "thread_id": thread_id,
                "scenario_id": scenario_id,
                "error": "env_locked",
            }

    work_dir = Path(os.environ.get("SASORI_WORK_DIR", "/tmp/sasori-worker")) / thread_id
    work_dir.mkdir(parents=True, exist_ok=True)
    use_openrouter = bool(os.environ.get("OPENROUTER_API_KEY", "").strip())

    sandbox_root = work_dir / "dev_sandbox"
    workspace_dir = sandbox_root / "workspace"
    state_file = work_dir / "env_state.json"

    saved_state: dict[str, object] | None = None
    saved_files: dict[str, bytes] = {}
    if not reset and state_file.is_file() and workspace_dir.is_dir():
        loaded = json.loads(state_file.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            saved_state = loaded
            saved_files = _snapshot_workspace(workspace_dir)

    dev_runner = DevSandboxRunner(
        sandbox_root,
        use_openrouter=use_openrouter,
        scenario_id=scenario_id,
    )
    graph_runner = LangGraphAgentRunner(
        checkpoint_db=work_dir / "langgraph_checkpoints.sqlite",
        telemetry=telemetry,
    )
    try:
        if saved_state is not None:
            _restore_episode_state(dev_runner, workspace_dir, saved_state, saved_files)
        elif reset or (dev_runner.env.tick == 0 and not state_file.exists()):
            dev_runner.reset(scenario_id=scenario_id)

        dev_runner.env.tick += 1
        result = await graph_runner.step(
            dev_runner.agent,
            dev_runner.env,
            thread_id=thread_id,
            fallback_planner=_offline_dev_planner,
        )
        state_payload = {
            "scenario_id": dev_runner.env.scenario_id,
            "tick": dev_runner.env.tick,
            "tests_passed": dev_runner.env.tests_passed,
            "tests_stale": dev_runner.env.tests_stale,
            "last_test_output": dev_runner.env.last_test_output,
            "last_event": dev_runner.env.last_event,
            "files_read": sorted(dev_runner.env.files_read),
            "patches_applied": dev_runner.env.patches_applied,
            "failed_actions": dev_runner.env.failed_actions,
        }
        state_file.write_text(json.dumps(state_payload), encoding="utf-8")
        return {
            "ok": True,
            "thread_id": thread_id,
            "scenario_id": scenario_id,
            **result,
        }
    finally:
        await graph_runner.aclose()
        dev_runner.close()
        await asyncio.to_thread(telemetry.flush)
        if lock is not None and lock_token is not None:
            await asyncio.to_thread(lock.release, thread_id, lock_token)


class WorkerSettings:
    """ARQ worker settings for Sasori cluster jobs."""

    functions: ClassVar[list[object]] = [run_agent_step_job]
    redis_settings = RedisSettings.from_dsn(
        os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    )
