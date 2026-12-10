"""The bounded read-only scout: same loop, no writes, one compressed answer."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from heare.core.state import State
from heare.reactive.agent.run_store import RunStore
from heare.reactive.agent.subagent import ReadOnlyTools, run_children, run_read_only


class _Box:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def verbs(self):
        async def run(args: dict) -> str:
            self.calls.append(str(args.get("name") or ""))
            return "ok"

        return {
            "read_file": ({"type": "function", "function": {"name": "read_file"}}, run),
            "write_file": ({"type": "function", "function": {"name": "write_file"}}, run),
            "reviewers": ({"type": "function", "function": {"name": "reviewers"}}, run),
        }

    def read_only(self, name: str) -> bool:
        return name in {"read_file", "reviewers"}

    def acknowledging(self) -> set[str]:
        return set()


def test_the_child_sees_only_read_tools():
    box = _Box()
    child = ReadOnlyTools(box)

    assert set(child.verbs()) == {"read_file"}
    assert child.read_only("read_file") is True
    assert child.read_only("write_file") is False
    assert child.acknowledging() == set()

    assert "may not read secrets" in asyncio.run(
        child.verbs()["read_file"][1]({"path": "~/.ssh/id_rsa"}))


@pytest.mark.asyncio
async def test_the_child_returns_only_its_answer(monkeypatch):
    class _Settings:
        deepseek_api_key = "test"
        llm_provider = "deepseek"

    seen_tools: list[list[str]] = []

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        seen_tools.append([((t.get("function") or {}).get("name") or "") for t in (tools or [])])
        yield {"type": "delta", "text": "found: calc.py has add()"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    answer = await run_read_only(_Settings(), _Box(), "find add", role="scout")

    assert answer == "found: calc.py has add()"
    assert "write_file" not in seen_tools[0]
    assert "read_file" in seen_tools[0]


@pytest.mark.asyncio
async def test_two_scouts_run_in_parallel_and_share_a_parent(tmp_path):
    class _Settings:
        deepseek_api_key = "test"
        llm_provider = "deepseek"

    entered = 0
    release = asyncio.Event()

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal entered
        entered += 1
        mine = entered
        if entered == 2:
            release.set()
        await asyncio.wait_for(release.wait(), 1.0)
        yield {"type": "delta", "text": f"answer {mine}"}

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    store = RunStore(tmp_path / "runs.sqlite")
    try:
        results = await run_children(
            _Settings(), _Box(), ["one", "two"], parent_run_id="root", store=store)
    finally:
        monkeypatch.undo()

    assert [result.summary for result in results] == ["answer 1", "answer 2"]
    children = store.children("root")
    assert len(children) == 2
    assert all(child.state == "done" for child in children)


@pytest.mark.asyncio
async def test_reviewers_ask_two_independent_angles():
    from heare.reactive.tools.subagent import _reviewers
    from heare.reactive.tools.spec import ToolContext

    calls: list[tuple[list[str], str]] = []

    async def fan_out(briefs, role):
        calls.append((briefs, role))
        return "finding 1\n\nfinding 2"

    ctx = ToolContext(
        memory=None, state=State(), reminders=None, now=lambda: 0.0,
        plans=None, pins=None, memory_tool=None, skills_dir=None,
        record_said=None, subagents=fan_out,
    )
    answer = await _reviewers({"diff": "- old\n+ new"}, ctx)

    assert answer.startswith("finding 1")
    assert calls[0][1] == "reviewer"
    assert len(calls[0][0]) == 2
    assert "correctness" in calls[0][0][0]
    assert "regressions" in calls[0][0][1]


@pytest.mark.asyncio
async def test_a_worker_writes_only_in_a_worktree_and_returns_a_patch(monkeypatch, tmp_path):
    import subprocess

    from heare.reactive.agent.contracts import Budget, TaskBrief
    from heare.reactive.agent.run_store import RunStore
    from heare.reactive.agent.subagent import run_worker

    class _WritingBox:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def verbs(self):
            async def run(args: dict) -> str:
                self.calls.append(("write_file", dict(args)))
                path = Path(str(args["path"]))
                path.write_text(str(args["content"]))
                return "written"

            return {"write_file": (
                {"type": "function", "function": {"name": "write_file"}}, run)}

        def read_only(self, name: str) -> bool:
            return False

        def acknowledging(self) -> set[str]:
            return set()

    class _Settings:
        deepseek_api_key = "test"
        llm_provider = "deepseek"

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=Eval", "-c", "user.email=eval@example.com",
                  "commit", "-q", "-m", "seed"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    turns = 0

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal turns
        turns += 1
        if turns == 1:
            yield {"type": "tool_call", "id": "c1", "name": "write_file",
                   "arguments": '{"path": "calc.py", "content": "def add(a, b):\\n    return a + b\\n"}'}
        else:
            yield {"type": "delta", "text": "fixed"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    box = _WritingBox()
    result = await run_worker(
        _Settings(), box,
        TaskBrief(role="worker", goal="fix add", budget=Budget(steps=4)),
        str(repo), store=RunStore(tmp_path / "runs.sqlite"),
    )

    assert result.status == "done"
    assert result.summary == "fixed"
    assert "+    return a + b" in "".join(result.artifacts)
    assert len(result.commit) == 40
    subprocess.run(["git", "cat-file", "-e", f"{result.commit}^{{commit}}"],
                   cwd=repo, check=True)
    assert "def add(a, b):\n    return a - b\n" == (repo / "calc.py").read_text()
    subprocess.run(["git", "apply", "--check", "-"], cwd=repo,
                   input=result.artifacts[0], text=True, check=True)

    # The gate merges that immutable commit into another branch.
    from heare.reactive.agent.merge_queue import MergeGate

    subprocess.run(["git", "branch", "release"], cwd=repo, check=True)
    merged = MergeGate(repo, "release", "grep -q 'return a + b' calc.py").attempt(
        result.commit)
    assert merged.status == "merged"
    assert "return a + b" in subprocess.run(
        ["git", "-C", str(repo), "show", "release:calc.py"],
        capture_output=True, text=True, check=True).stdout


@pytest.mark.asyncio
async def test_worker_fan_out_uses_one_worktree_per_child(monkeypatch, tmp_path):
    import subprocess

    from heare.reactive.agent.run_store import RunStore
    from heare.reactive.agent.subagent import run_workers

    class _Settings:
        deepseek_api_key = "test"
        llm_provider = "deepseek"

    class _Box:
        def verbs(self):
            async def run(args: dict) -> str:
                Path(str(args["path"])).write_text(str(args["content"]))
                return "written"
            return {"write_file": ({"type": "function", "function": {"name": "write_file"}}, run)}

        def read_only(self, name: str) -> bool:
            return False

        def acknowledging(self) -> set[str]:
            return set()

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=Eval", "-c", "user.email=eval@example.com",
                  "commit", "-q", "-m", "seed"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        if not any(m.get("role") == "tool" for m in messages):
            yield {"type": "tool_call", "id": "c1", "name": "write_file",
                   "arguments": '{"path": "calc.py", "content": "def add(a, b):\\n    return a + b\\n"}'}
        else:
            yield {"type": "delta", "text": "fixed"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    store = RunStore(tmp_path / "runs.sqlite")
    results = await run_workers(
        _Settings(), _Box(), ["fix one", "fix two"], str(repo),
        parent_run_id="root", store=store,
    )

    assert len(results) == 2 and all(result.status == "done" for result in results)
    assert all("+    return a + b" in result.artifacts[0] for result in results)
    assert len(store.children("root")) == 2
    assert (repo / "calc.py").read_text() == "def add(a, b):\n    return a - b\n"


def test_workspace_tools_expose_files_only_and_refuse_escape(tmp_path):
    from heare.reactive.agent.subagent import WorkspaceTools

    class _Box:
        def __init__(self):
            self.calls = []
        def verbs(self):
            async def run(args):
                self.calls.append(args)
                return "written"

            return {
                "write_file": ({"type": "function", "function": {"name": "write_file"}}, run),
                "read_file": ({"type": "function", "function": {"name": "read_file"}}, run),
                "run": ({"type": "function", "function": {"name": "run"}}, run),
                "verify": ({"type": "function", "function": {"name": "verify"}}, run),
                "remember": ({"type": "function", "function": {"name": "remember"}}, run),
            }
        def read_only(self, name): return False
        def acknowledging(self): return {"run", "verify"}

    root = tmp_path / "tree"
    root.mkdir()
    box = WorkspaceTools(_Box(), root)
    # No person sits at the gate in a child loop, so no exec and no core tools.
    assert set(box.verbs()) == {"write_file", "read_file"}

    result = asyncio.run(box.verbs()["write_file"][1](
        {"path": "../escape.txt", "content": "x"}))
    assert result.startswith("Failed: path is outside")
    assert not (tmp_path / "escape.txt").exists()

    secret = asyncio.run(box.verbs()["write_file"][1](
        {"path": "~/.ssh/id_rsa", "content": "x"}))
    assert "may not touch secrets" in secret


@pytest.mark.asyncio
async def test_a_failed_worker_marks_the_run_failed_and_leaves_main_alone(monkeypatch, tmp_path):
    import subprocess

    from heare.reactive.agent.contracts import Budget, TaskBrief
    from heare.reactive.agent.run_store import RunStore
    from heare.reactive.agent.subagent import run_worker

    class _Settings:
        deepseek_api_key = "test"
        llm_provider = "deepseek"

    class _Box:
        def verbs(self): return {}
        def read_only(self, name): return False
        def acknowledging(self): return set()

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=Eval", "-c", "user.email=eval@example.com",
                  "commit", "-q", "-m", "seed"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    async def broken(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        raise RuntimeError("model died")
        yield {}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", broken)
    store = RunStore(tmp_path / "runs.sqlite")
    result = await run_worker(
        _Settings(), _Box(), TaskBrief(role="worker", goal="x", budget=Budget(steps=2)),
        str(repo), store=store)

    assert result.status == "failed" and "model died" in result.summary
    rows = store.children("")
    assert len(rows) == 1 and rows[0].state == "failed"
    assert (repo / "calc.py").read_text() == "def add(a, b):\n    return a - b\n"


def test_a_patch_ignores_caches_and_bytecode_outside_pycache(tmp_path):
    import subprocess

    from heare.reactive.agent.subagent import _diff_files

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("x = 1\n")
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=Eval", "-c", "user.email=eval@example.com",
                  "commit", "-q", "-m", "seed"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (repo / "calc.py").write_text("x = 2\n")
    (repo / "libfoo.so").write_bytes(b"\0binary")
    (repo / "loose.pyc").write_bytes(b"\0binary")

    assert [item["file"] for item in _diff_files(repo)] == ["calc.py"]


@pytest.mark.asyncio
async def test_a_child_keeps_its_lease_alive_while_it_works(monkeypatch):
    class _Settings:
        deepseek_api_key = "test"
        llm_provider = "deepseek"

    class _Store:
        def __init__(self):
            self.beats = 0
            self.finished = ""
        def start(self, run):
            self.run_id = run.run_id
        def heartbeat(self, run_id):
            self.beats += 1
        def finish(self, run_id, state, result=None):
            self.finished = state

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        yield {"type": "delta", "text": "found"}
        yield {"type": "delta", "text": " it"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    monkeypatch.setattr("heare.reactive.agent.subagent._BEAT_S", 0.0)
    store = _Store()
    from heare.reactive.agent.contracts import TaskBrief
    from heare.reactive.agent.subagent import run_child

    result = await run_child(
        _Settings(), _Box(),
        TaskBrief(role="scout", goal="find add"), store=store)
    assert result.summary == "found it"
    assert store.beats >= 1
    assert store.finished == "done"
