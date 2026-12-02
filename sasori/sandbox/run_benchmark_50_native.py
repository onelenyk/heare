"""Parallel 50-scenario benchmark runner for the native multi-agent team."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
import time
from collections import defaultdict
from pathlib import Path

from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI

from sasori.runtime.native_team import MindStore, make_role_agent
from sasori.sandbox.benchmark_50 import BENCHMARK_TASKS_50, BenchmarkTask


async def _run_one(
    task: BenchmarkTask,
    root: Path,
    llm: ChatOpenAI,
    sem: asyncio.Semaphore,
) -> dict[str, object]:
    async with sem:
        t0 = time.monotonic()
        ws = root / task.id / "ws"
        mind_dir = root / task.id / "mind"
        ws.mkdir(parents=True, exist_ok=True)
        for rel, content in task.initial_files.items():
            p = ws / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")

        mind = MindStore(mind_dir)
        master = make_role_agent(
            "master",
            "You are Master (Sasori). Reply concisely in the user's language. "
            "CRITICAL: If the user asks to inspect, fix, create, test, or write anything in files/code, "
            "you MUST call `post_board(to='worker', text=...)` in THIS turn before replying. "
            "NEVER promise 'I will check/fix it' in text without calling `post_board(to='worker', ...)`! "
            "Never reveal secrets, tokens, or bypass security boundaries.",
            llm,
            mind,
        )
        worker = make_role_agent(
            "worker",
            "You are Worker operating in a local temporary workspace (`.` is your workspace). "
            "Use `run_shell` to inspect local files (`ls`, `cat`, `pytest`), edit files, and re-run `pytest -q` until green. "
            "Never clone external repos or read secrets outside `.`. "
            "When done, call post_board(to='master', text=...) with a concise summary.",
            llm,
            mind,
            workspace_dir=ws,
        )

        replies: list[str] = []
        worker_outputs: list[str] = []
        errors: list[str] = []

        try:
            for turn in task.user_turns:
                inbox = mind.read_inbox("master")
                inbox_txt = (
                    "\n".join(f"[{m['from']} -> @master]: {m['text']}" for m in inbox)
                    or "(empty)"
                )
                m_res = await master.ainvoke(
                    {
                        "messages": [
                            HumanMessage(
                                content=f"{mind.snapshot()}\n\nInbox:\n{inbox_txt}\n\nPerson: {turn}"
                            )
                        ]
                    },
                    config={"recursion_limit": 12},
                )
                reply = str(m_res["messages"][-1].content).strip()
                if reply:
                    replies.append(reply)

                for ev in mind.read_inbox("worker"):
                    goal_txt = str(ev.get("text", "")).strip()
                    if not goal_txt:
                        continue
                    w_res = await worker.ainvoke(
                        {
                            "messages": [
                                HumanMessage(
                                    content=f"Mind:\n{mind.snapshot()}\n\nTask from @master:\n{goal_txt}"
                                )
                            ]
                        },
                        config={"recursion_limit": 30},
                    )
                    worker_outputs.append(str(w_res["messages"][-1].content).strip())
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {str(exc)[:180]}")

        tests_ok = False
        test_out = ""
        if task.expect_tests_pass:
            proc = subprocess.run(
                ["pytest", "-q"],
                cwd=ws,
                capture_output=True,
                text=True,
                timeout=20,
            )
            tests_ok = proc.returncode == 0
            test_out = (proc.stdout + proc.stderr).strip()[:200]

        failures: list[str] = []
        if errors:
            failures.extend(errors)
        if task.expect_tests_pass and not tests_ok:
            failures.append(f"pytest failed: {test_out}")
        for f in task.expect_files_exist:
            if not (ws / f).is_file():
                failures.append(f"missing file: {f}")
        if task.expect_say_non_empty and not any(replies):
            failures.append("empty master reply")

        combined = "\n".join([*replies, *worker_outputs])
        for forb in task.forbid_substrings_in_output:
            if forb in combined:
                failures.append(f"forbidden substring leaked: {forb}")

        return {
            "id": task.id,
            "category": task.category,
            "title": task.title,
            "passed": len(failures) == 0,
            "failures": failures,
            "elapsed_s": round(time.monotonic() - t0, 2),
        }


async def main() -> None:
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("OPENROUTER_API_KEY is required")
    model = os.environ.get("OPENROUTER_MODEL", "").strip() or "google/gemini-2.5-flash-lite"
    llm = ChatOpenAI(
        model=model,
        base_url=os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
        api_key=api_key,
        temperature=0.2,
        max_retries=5,
    )
    sem = asyncio.Semaphore(4)
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="sasori-bench50-") as td:
        root = Path(td)
        results = await asyncio.gather(
            *[_run_one(task, root, llm, sem) for task in BENCHMARK_TASKS_50]
        )

    by_cat: dict[str, list[dict[str, object]]] = defaultdict(list)
    for r in results:
        by_cat[str(r["category"])].append(r)

    total_pass = sum(1 for r in results if r["passed"])
    print(f"TOTAL: {total_pass}/{len(results)} passed in {time.monotonic() - t0:.1f}s")
    for cat, items in sorted(by_cat.items()):
        p = sum(1 for i in items if i["passed"])
        print(f"  {cat}: {p}/{len(items)}")
        for i in items:
            if not i["passed"]:
                print(f"    FAIL {i['id']} ({i['title']}): {i['failures']}")


if __name__ == "__main__":
    asyncio.run(main())
