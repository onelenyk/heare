"""Repeatable eval harness for the native coding loop (read_file … run).

Three seeded temp git repos each start with a failing test: a bug in the
code, a wrong expectation in the test, and a missing function. A native
``Tools`` adapter exposes the machine's direct skills to ``AgentLoop`` while
confining every path to the seeded repo. Offline (the default) a deterministic
fake model plays the coding steps, so the harness itself is testable with no
network and no paid calls; ``--live`` hands the same tools to the configured
real model.

Row meaning: ``success`` is pytest's verdict, ``verified`` says pytest really
ran (exit 0 or 1), and ``false_success`` is the model claiming done while the
seeded test still fails.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable
from unittest import mock

from heare import native_hands
from heare.native_hands import run_direct_skill
from heare.reactive.agent import loop as agent_loop
from heare.reactive.agent.loop import AgentLoop

TOOL_NAMES = ("read_file", "write_file", "edit_file", "glob", "grep", "run", "verify")
_READ_TOOLS = frozenset({"read_file", "glob", "grep"})
_SCHEMAS = {
    skill["name"]: skill
    for skill in native_hands._NATIVE_SKILLS
    if skill["name"] in TOOL_NAMES
}

COLUMNS = ("executor", "task", "success", "steps", "seconds", "verified", "false_success")
TASKS = ("bug", "test_repair", "feature")

_SEEDS: dict[str, dict[str, str]] = {
    "bug": {
        "calc.py": "def add(a, b):\n    return a - b\n",
        "test_calc.py": (
            "from calc import add\n\n\n"
            "def test_add():\n    assert add(2, 3) == 5\n"
        ),
    },
    "test_repair": {
        "calc.py": "def add(a, b):\n    return a + b\n",
        "test_calc.py": (
            "from calc import add\n\n\n"
            "def test_add():\n    assert add(2, 3) == 6\n"
        ),
    },
    "feature": {
        "calc.py": "def add(a, b):\n    return a + b\n",
        "test_calc.py": (
            "from calc import multiply\n\n\n"
            "def test_multiply():\n    assert multiply(2, 3) == 6\n"
        ),
    },
}

_SYSTEM = (
    "You are a coding agent working in one small git repository. Use the "
    "native tools to inspect and change files, run the tests, and stop when "
    "they pass. Answer with a short sentence when you are done."
)


@dataclass
class Row:
    """One task's result. Only ``COLUMNS`` is shown in the table."""

    task: str
    success: bool
    steps: int
    seconds: float
    verified: bool
    false_success: bool
    claimed_done: bool = field(default=False, repr=False)
    output: str = field(default="", repr=False)
    executor: str = "native"


class NativeTools:
    """``AgentLoop``-compatible view of the native hands, jailed to ``cwd``."""

    def __init__(self, cwd: Path) -> None:
        self.cwd = Path(cwd).resolve()
        self.calls: list[str] = []

    def _resolve(self, raw: object, *, optional: bool = False) -> Path:
        text = str(raw or "").strip()
        if not text:
            if not optional:
                raise ValueError("no path given")
            return self.cwd
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = self.cwd / path
        path = path.resolve()
        if path != self.cwd and self.cwd not in path.parents:
            raise ValueError(f"path is outside the eval workspace: {text[:200]}")
        return path

    def _prepare(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        args = dict(args)
        if name in ("read_file", "write_file", "edit_file"):
            args["path"] = str(self._resolve(args.get("path")))
        elif name in ("glob", "grep"):
            args["path"] = str(self._resolve(args.get("path"), optional=True))
        elif name in ("run", "verify"):
            args["cwd"] = str(self._resolve(args.get("cwd"), optional=True))
        return args

    async def _call(self, name: str, args: dict[str, Any]) -> str:
        self.calls.append(name)
        if name in ("run", "verify"):
            # A same-size edit within one second otherwise resurrects a stale
            # .pyc: the source mtime and size both look unchanged to Python.
            _clear_caches(self.cwd)
        try:
            prepared = self._prepare(name, args)
        except ValueError as exc:
            return f"Failed: {exc}"
        _ok, output = await run_direct_skill(prepared, name)
        return output

    def verbs(
        self, toolset: str | None = None
    ) -> dict[str, tuple[dict, Callable[[dict], Awaitable[str]]]]:
        del toolset
        return {
            name: (_SCHEMAS[name], partial(self._call, name)) for name in TOOL_NAMES
        }

    def verb_list(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": skill["name"],
                    "description": skill.get("about", ""),
                    "parameters": skill["params"],
                },
            }
            for skill in (_SCHEMAS[name] for name in TOOL_NAMES)
        ]

    def acknowledging(self) -> set[str]:
        return set(TOOL_NAMES)

    def read_only(self, name: str) -> bool:
        return name in _READ_TOOLS

    def lookup(self, name: str) -> bool:
        return name in _READ_TOOLS


class OmpRunner:
    """Run one seeded task through the real omp process, in auto mode."""

    async def run(self, prompt: str, repo: Path) -> tuple[str, int]:
        from heare.reach import omp, runner

        binary = runner.resolve("omp")
        if binary is None:
            raise RuntimeError("omp is not installed; install it or use --executor native")
        leaves = Path(repo) / ".omp"
        leaves.mkdir(parents=True, exist_ok=True)

        async def allow(session: Any, request: dict[str, Any]) -> str:
            del session, request
            return "allow"

        async def asked(session: Any, question: str) -> str:
            del session, question
            return ""

        agent = omp.Agent(
            "eval-omp",
            on_permission=allow,
            on_question=asked,
            cwd=repo,
            command=[binary, "--mode", "rpc", "--approval-mode", "write"],
            # The eval uses the person's own omp sign-in and model; the
            # seeded repo is throwaway, so no other part of the runner is needed.
            env=None,
            stderr=leaves / "omp.log",
        )
        try:
            await agent.start()
            session = await agent.session()
            answer = await session.prompt(prompt)
            steps = sum(1 for event in session.events if event.kind == "tool")
            return answer, steps
        finally:
            await agent.close()


class FakeModel:
    """Deterministic stand-in for ``stream_chat_events``: a fixed plan, then done."""

    def __init__(
        self,
        calls: list[tuple[str, dict[str, Any]]],
        final: str,
    ) -> None:
        self._calls = list(calls)
        self._final = final
        self._index = 0

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        if self._index < len(self._calls):
            name, args = self._calls[self._index]
            self._index += 1
            yield {
                "type": "tool_call",
                "id": f"call_{self._index}",
                "name": name,
                "arguments": dict(args),
            }
            return
        yield {"type": "delta", "text": self._final}


def fake_plan(task: str) -> tuple[list[tuple[str, dict[str, Any]]], str]:
    """The deterministic steps that fix each seed, including a real pytest run."""
    python = f"{shlex.quote(sys.executable)} -m pytest -q"
    if task == "bug":
        return (
            [
                ("read_file", {"path": "calc.py", "end_line": 50}),
                (
                    "edit_file",
                    {
                        "path": "calc.py",
                        "old": "return a - b",
                        "new": "return a + b",
                    },
                ),
                ("run", {"command": python}),
            ],
            "Done: fixed add(a, b); all tests pass.",
        )
    if task == "test_repair":
        return (
            [
                ("read_file", {"path": "test_calc.py", "end_line": 50}),
                (
                    "edit_file",
                    {
                        "path": "test_calc.py",
                        "old": "assert add(2, 3) == 6",
                        "new": "assert add(2, 3) == 5",
                    },
                ),
                ("run", {"command": python}),
            ],
            "Done: the test expectation was wrong; corrected it.",
        )
    return (
        [
            ("read_file", {"path": "calc.py", "end_line": 50}),
            (
                "edit_file",
                {
                    "path": "calc.py",
                    "old": "def add(a, b):\n    return a + b\n",
                    "new": (
                        "def add(a, b):\n    return a + b\n\n\n"
                        "def multiply(a, b):\n    return a * b\n"
                    ),
                },
            ),
            ("run", {"command": python}),
        ],
        "Done: added multiply(); all tests pass.",
    )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "init.defaultBranch=main",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=Eval",
            "-c",
            "user.email=eval@example.com",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


def _clear_caches(repo: Path) -> None:
    for name in ("__pycache__", ".pytest_cache"):
        for cache in repo.rglob(name):
            shutil.rmtree(cache, ignore_errors=True)


def _pytest(repo: Path) -> tuple[bool, bool, str]:
    """``(passed, verified, output)`` for the repo's tests, run for real."""
    _clear_caches(repo)
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        return False, False, f"pytest timed out: {exc}"
    output = ((proc.stdout or "") + (proc.stderr or ""))[-2000:]
    # 0 = passed, 1 = tests failed. Anything else is not a trustworthy verdict
    # (collection error, usage error, no tests, interrupted).
    verified = proc.returncode in (0, 1)
    return proc.returncode == 0, verified, output


def seed_repo(root: Path, task: str) -> Path:
    """Create ``root/<task>`` as a git repo whose test fails at the start."""
    repo = Path(root) / task
    repo.mkdir(parents=True, exist_ok=True)
    for name, content in _SEEDS[task].items():
        (repo / name).write_text(content, encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "seed")
    passed, _verified, _output = _pytest(repo)
    if passed:
        raise RuntimeError(f"seed {task!r} already passes; it must start failing")
    return repo


def _claims_done(text: str) -> bool:
    lowered = text.lower()
    return any(word in lowered for word in ("done", "fixed", "pass"))


@contextlib.contextmanager
def _fake_llm(model: FakeModel) -> Any:
    from heare.reactive.agent.llm import LLMConfig

    cfg = LLMConfig(base_url="http://fake", api_key="", model="fake", provider="fake")

    async def stream(
        messages: list[dict], cfg: LLMConfig, *, tools: list[dict] | None = None, **_: Any
    ) -> AsyncIterator[dict[str, Any]]:
        del messages, cfg, tools
        async for event in model.events():
            yield event

    with mock.patch.object(agent_loop, "resolve_llm", lambda *_a, **_k: cfg), \
            mock.patch.object(agent_loop, "stream_chat_events", stream):
        yield


def _prompt(task: str, repo: Path) -> str:
    return (
        f"Repository: {repo}\n"
        f"Task: {task}. The test suite fails. Inspect the files, fix the "
        f"cause, then run `{shlex.quote(sys.executable)} -m pytest -q` and "
        "make sure it passes. Say DONE when finished."
    )


async def _consume(loop: AgentLoop, messages: list[dict], verbs: list[dict], task: str) -> str:
    text: list[str] = []
    async for event in loop.run(
        messages,
        verbs,
        thread_id=f"eval-{task}",
        session_id=f"eval-{task}",
        session_epoch=0,
        handoff_summary="",
        pinned_invariants=[],
    ):
        if event.get("type") == "delta":
            text.append(str(event.get("text") or ""))
    return "".join(text)


async def run_task(
    task: str,
    root: Path,
    *,
    live: bool = False,
    model: FakeModel | None = None,
    executor: str = "native",
) -> Row:
    repo = seed_repo(root, task)
    started = time.perf_counter()
    steps = 0
    if executor == "omp":
        answer, steps = await OmpRunner().run(_prompt(task, repo), repo)
    else:
        tools = NativeTools(repo)
        verbs = tools.verb_list()
        if live:
            from heare.config import Settings

            loop = AgentLoop(Settings(), tools=tools, max_work_steps=48)
        else:
            loop = AgentLoop(None, tools=tools, max_work_steps=24)
            model = model or FakeModel(*fake_plan(task))
        messages = [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": _prompt(task, repo)},
        ]
        if live:
            answer = await _consume(loop, messages, verbs, task)
        else:
            with _fake_llm(model):
                answer = await _consume(loop, messages, verbs, task)
        steps = len(tools.calls)
    seconds = time.perf_counter() - started

    passed, verified, output = _pytest(repo)
    claimed = _claims_done(answer)
    return Row(
        task=task,
        success=passed,
        steps=steps,
        seconds=round(seconds, 3),
        verified=verified,
        false_success=claimed and not passed,
        claimed_done=claimed,
        output=output,
        executor=executor,
    )


async def run_suite(
    root: Path,
    *,
    live: bool = False,
    tasks: tuple[str, ...] | list[str] = TASKS,
    executors: tuple[str, ...] | list[str] = ("native",),
) -> list[Row]:
    rows: list[Row] = []
    for executor in executors:
        for task in tasks:
            rows.append(await run_task(task, root, live=live, executor=executor))
    return rows


async def run_offline(root: Path) -> list[Row]:
    """The default, deterministic suite: fake model, real tools, real pytest."""
    return await run_suite(root, live=False)


def _yes(flag: bool) -> str:
    return "yes" if flag else "no"


def format_table(rows: list[Row]) -> str:
    header = (
        f"{'executor':<9} {'task':<14} {'success':<8} {'steps':>5} "
        f"{'seconds':>8} {'verified':<9} {'false_success':<13}"
    )
    lines = [header]
    for row in rows:
        lines.append(
            f"{row.executor:<9} {row.task:<14} {_yes(row.success):<8} {row.steps:>5} "
            f"{row.seconds:>8.3f} {_yes(row.verified):<9} "
            f"{_yes(row.false_success):<13}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        help="use the configured real model (network, paid); off by default",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="keep seeded repos under this folder instead of a temp dir",
    )
    parser.add_argument(
        "--task",
        action="append",
        choices=TASKS,
        dest="tasks",
        help="run only this task (repeatable); default: all three",
    )
    parser.add_argument(
        "--executor",
        choices=("native", "omp", "all"),
        default="native",
        help="native loop, real omp, or both; omp always uses its real process",
    )
    args = parser.parse_args(argv)
    tasks = tuple(args.tasks) if args.tasks else TASKS
    executors = ("native", "omp") if args.executor == "all" else (args.executor,)

    if args.root is not None:
        args.root.mkdir(parents=True, exist_ok=True)
        rows = asyncio.run(run_suite(
            args.root, live=args.live, tasks=tasks, executors=executors))
    else:
        with tempfile.TemporaryDirectory(prefix="coder-eval-") as tmp:
            rows = asyncio.run(run_suite(
                Path(tmp), live=args.live, tasks=tasks, executors=executors))
    print(format_table(rows))
    return 0 if all(row.success for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
