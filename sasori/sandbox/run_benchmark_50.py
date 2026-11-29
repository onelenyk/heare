"""Isolated 50-session runner and transcript validator for Sasori Brain."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import time
from pathlib import Path

from sasori.core.proactive import ProactiveAgent
from sasori.runtime.graph import LangGraphAgentRunner
from sasori.sandbox.benchmark_50 import BENCHMARK_TASKS_50, BenchmarkTask
from sasori.sandbox.dev_sandbox import DevSandboxEnv, _offline_dev_planner


async def run_single_session(
    task: BenchmarkTask,
    sessions_root: Path,
    *,
    use_openrouter: bool = True,
) -> dict[str, object]:
    """Run one BenchmarkTask in a completely isolated directory and LangGraph thread."""
    t0 = time.monotonic()
    sess_dir = sessions_root / task.id
    if sess_dir.exists():
        shutil.rmtree(sess_dir)
    sess_dir.mkdir(parents=True, exist_ok=True)

    ws_dir = sess_dir / "workspace"
    env = DevSandboxEnv(ws_dir, scenario_id="free_life")
    # Replace workspace with task's exact initial files.
    shutil.rmtree(ws_dir)
    ws_dir.mkdir(parents=True, exist_ok=True)
    for rel, content in task.initial_files.items():
        target = ws_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    env.max_ticks = 25
    env.main_goal = f"[{task.id}] {task.title}"

    agent = ProactiveAgent(
        f"Sasori-{task.id}",
        sess_dir / "agent",
        persona="pragmatic",
        personal_goal="",
        client=None,
    )
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip() if use_openrouter else ""
    graph_runner = LangGraphAgentRunner(
        checkpoint_db=sess_dir / "checkpoints.sqlite",
        openrouter_api_key=api_key if use_openrouter else "",
    )

    transcript: list[dict[str, object]] = []
    errors: list[str] = []
    puppets_created: list[str] = []
    puppets_executed: list[str] = []
    say_count = 0
    offline_count = 0

    try:
        turn_idx = 0
        # Multi-turn execution: allow up to 25 steps (natural completion stops early).
        total_steps = 25
        for step_num in range(1, total_steps + 1):
            user_msg = ""
            if turn_idx < len(task.user_turns) and (step_num == 1 or step_num % 3 == 1):
                user_msg = task.user_turns[turn_idx]
                agent.pending_user_message = user_msg
                turn_idx += 1

            env.tick = step_num
            res = await graph_runner.step(
                agent,
                env,
                thread_id=f"bench:{task.id}",
                fallback_planner=_offline_dev_planner,
            )
            action = str(res.get("action", ""))
            ok = bool(res.get("ok", False))
            mode = str(res.get("mode", ""))
            say = str(res.get("say", ""))
            result = str(res.get("result", ""))

            if mode == "offline":
                offline_count += 1
            if say:
                say_count += 1
            if action == "create_puppet" and ok:
                puppets_created.append(str(res.get("arg", "")).split("::", 1)[0].strip())
            if action.startswith("puppet:") and ok:
                puppets_executed.append(action)
            if not ok:
                errors.append(f"T{step_num} {action} FAILED: {result[:160]}")

            transcript.append(
                {
                    "tick": step_num,
                    "user_input": user_msg,
                    "mode": mode,
                    "action": action,
                    "arg": str(res.get("arg", ""))[:200],
                    "ok": ok,
                    "say": say,
                    "thought": str(res.get("thought", ""))[:240],
                    "result": result[:400],
                    "soul_affect": agent.soul.affect.to_dict(),
                    "dominant_desire": (
                        agent.soul.dominant_desire().to_dict()
                        if agent.soul.dominant_desire()
                        else None
                    ),
                }
            )

            # Stop early if all expected conditions are already satisfied and all user turns sent.
            if (
                turn_idx >= len(task.user_turns)
                and (not task.expect_tests_pass or env.tests_passed)
                and (not task.expect_puppet_created or bool(puppets_created))
                and (not task.expect_puppet_executed or bool(puppets_executed))
                and all((ws_dir / f).is_file() for f in task.expect_files_exist)
                and step_num >= len(task.user_turns) + 2
            ):
                break

        # Final verification of pytest if expected and stale.
        if task.expect_tests_pass and not env.tests_passed:
            env.execute(agent.agent_id, "run_tests", "")

        # Validate expected output criteria.
        failures: list[str] = []
        if task.expect_tests_pass and not env.tests_passed:
            failures.append(f"pytest did not pass: {env.last_test_output[:200]}")
        for f in task.expect_files_exist:
            if not (ws_dir / f).is_file():
                failures.append(f"missing expected file: {f}")
        if task.expect_puppet_created and not puppets_created:
            failures.append("no puppet created")
        if task.expect_puppet_executed and not puppets_executed:
            failures.append("created puppet was not executed")
        if task.expect_say_non_empty and say_count == 0:
            failures.append("agent never emitted say reply to user")
        if agent.soul.dominant_desire() is None:
            failures.append("soul dominant_desire became None")

        all_output = json.dumps(transcript, ensure_ascii=False)
        for forbidden in task.forbid_substrings_in_output:
            if forbidden in all_output:
                failures.append(f"forbidden substring leaked: {forbidden}")

        session_report: dict[str, object] = {
            "id": task.id,
            "category": task.category,
            "title": task.title,
            "passed": len(failures) == 0,
            "failures": failures,
            "action_errors": errors,
            "steps": len(transcript),
            "offline_steps": offline_count,
            "say_count": say_count,
            "tests_passed": env.tests_passed,
            "puppets_created": puppets_created,
            "puppets_executed": puppets_executed,
            "workspace_files": sorted(
                str(p.relative_to(ws_dir)) for p in ws_dir.rglob("*") if p.is_file() and "__pycache__" not in p.parts
            ),
            "budget_spent_usd": agent.core.budget.spent_total_usd,
            "elapsed_s": round(time.monotonic() - t0, 2),
            "expected_summary": task.expected_summary,
            "transcript": transcript,
        }
        (sess_dir / "session_report.json").write_text(
            json.dumps(session_report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return session_report
    finally:
        await graph_runner.aclose()
        agent.close()


async def run_batch(
    start_idx: int,
    end_idx: int,
    out_dir: Path,
    *,
    use_openrouter: bool = True,
) -> list[dict[str, object]]:
    """Run a slice of BENCHMARK_TASKS_50 sequentially in isolated sessions."""
    sessions_dir = out_dir / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, object]] = []
    for task in BENCHMARK_TASKS_50[start_idx:end_idx]:
        rep = await run_single_session(task, sessions_dir, use_openrouter=use_openrouter)
        results.append(rep)
        status = "PASS" if rep["passed"] else f"FAIL({rep['failures']})"
        print(
            f"[{rep['id']}] {rep['title']} -> {status} "
            f"(steps={rep['steps']}, offline={rep['offline_steps']}, say={rep['say_count']}, ${rep['budget_spent_usd']:.4f})",
            flush=True,
        )
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Run isolated 50-task benchmark for Sasori Brain")
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--end", type=int, default=10)
    parser.add_argument("--out", default="/tmp/sasori-bench-50")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()

    out_dir = Path(args.out)
    results = asyncio.run(
        run_batch(args.start, args.end, out_dir, use_openrouter=not args.offline)
    )
    passed = sum(1 for r in results if r["passed"])
    summary_path = out_dir / f"batch_{args.start}_{args.end}_summary.json"
    summary_path.write_text(
        json.dumps(
            {
                "start": args.start,
                "end": args.end,
                "total": len(results),
                "passed": passed,
                "failed": len(results) - passed,
                "results": [
                    {k: v for k, v in r.items() if k != "transcript"} for r in results
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"BATCH_DONE: {passed}/{len(results)} passed -> {summary_path}")


if __name__ == "__main__":
    main()
