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
async def test_a_cancelled_worker_records_stopped(monkeypatch, tmp_path):
    import subprocess

    from heare.reactive.agent.contracts import Budget, TaskBrief
    from heare.reactive.agent.subagent import run_worker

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
        await asyncio.sleep(30)
        yield {"type": "delta", "text": "late"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    store = RunStore(tmp_path / "runs.sqlite")
    task = asyncio.create_task(run_worker(
        _Settings(), _Box(),
        TaskBrief(role="worker", goal="wait", budget=Budget(steps=4)),
        str(repo), store=store, run_id="worker-cancel",
    ))
    while store.get("worker-cancel") is None:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert store.get("worker-cancel").state == "stopped"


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


def test_workspace_tools_are_free_inside_and_ask_outside(tmp_path):
    from heare.reactive.agent.subagent import WorkspaceTools

    class _Box:
        def __init__(self):
            self.calls = []

        def verbs(self):
            async def run(args):
                self.calls.append(args)
                return "done"

            return {
                "write_file": ({"type": "function", "function": {"name": "write_file"}}, run),
                "read_file": ({"type": "function", "function": {"name": "read_file"}}, run),
                "run": ({"type": "function", "function": {"name": "run"}}, run),
                "verify": ({"type": "function", "function": {"name": "verify"}}, run),
                "remember": ({"type": "function", "function": {"name": "remember"}}, run),
                "merge": ({"type": "function", "function": {"name": "merge"}}, run),
            }

        def read_only(self, name): return False
        def acknowledging(self): return {"run", "verify", "merge"}

    root = tmp_path / "tree"
    root.mkdir()
    box = WorkspaceTools(_Box(), root)
    # The person approved the spawn: coding and exec are there, the person's
    # world and orchestration are not.
    assert set(box.verbs()) == {"write_file", "read_file", "run", "verify"}

    # Inside the worktree nothing asks: writes and commands are free.
    assert asyncio.run(box.verbs()["write_file"][1](
        {"path": "src/a.txt", "content": "x"})) == "done"
    assert asyncio.run(box.verbs()["run"][1](
        {"command": "pytest -q"})) == "done"

    # A path outside asks; a no does not run it.
    asked = []

    async def deny(name, args):
        asked.append((name, args))
        return False, "no"

    closed = WorkspaceTools(_Box(), root, approve=deny)
    result = asyncio.run(closed.verbs()["write_file"][1](
        {"path": "../escape.txt", "content": "x"}))
    assert "did not allow" in result
    assert asked and asked[0][1]["path"] == str(tmp_path / "escape.txt")
    assert not (tmp_path / "escape.txt").exists()

    # A yes lets it through.
    calls = []

    async def allow(name, args):
        calls.append(name)
        return True, ""

    opened = WorkspaceTools(_Box(), root, approve=allow)
    assert asyncio.run(opened.verbs()["write_file"][1](
        {"path": str(tmp_path / "outside.txt"), "content": "x"})) == "done"
    assert calls == ["write_file"]

    # Secrets are refused before any question.
    secret = asyncio.run(opened.verbs()["write_file"][1](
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
        def ensure_root(self, root):
            self.root = root
        def reserve(self, root, steps):
            return True
        def find(self, root, fingerprint):
            return None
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


@pytest.mark.asyncio
async def test_a_worker_runs_inside_and_asks_outside(monkeypatch, tmp_path):
    import subprocess

    from heare.reactive.agent.contracts import Budget, TaskBrief
    from heare.reactive.agent.subagent import run_worker

    class _Box:
        def __init__(self):
            self.commands = []

        def verbs(self):
            async def run(args):
                self.commands.append(str(args.get("command") or ""))
                return "ok"

            async def write(args):
                Path(str(args["path"])).write_text(str(args["content"]))
                return "written"

            return {
                "run": ({"type": "function", "function": {"name": "run"}}, run),
                "write_file": ({"type": "function", "function": {"name": "write_file"}}, write),
            }

        def read_only(self, name): return name == "read_file"
        def acknowledging(self): return {"run"}

    class _Settings:
        deepseek_api_key = "test"
        llm_provider = "deepseek"

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("x = 1\n")
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=Eval", "-c", "user.email=eval@example.com",
                  "commit", "-q", "-m", "seed"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    turns = 0

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal turns
        turns += 1
        if turns == 1:
            yield {"type": "tool_call", "id": "c1", "name": "run",
                   "arguments": '{"command": "pytest -q"}'}
        elif turns == 2:
            yield {"type": "tool_call", "id": "c2", "name": "write_file",
                   "arguments": '{"path": "../outside.txt", "content": "x"}'}
        else:
            yield {"type": "delta", "text": "done"}

    asks: list[str] = []

    async def gate(name, args):
        asks.append(str(args.get("path") or args.get("command") or ""))
        return False, "no"

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    box = _Box()
    result = await run_worker(
        _Settings(), box,
        TaskBrief(role="worker", goal="fix", budget=Budget(steps=5)), str(repo),
        approval_gate=gate,
    )

    assert box.commands == ["pytest -q"]  # inside the worktree: free
    assert asks and asks[0].endswith("outside.txt")  # outside: asked and denied
    assert not (tmp_path / "outside.txt").exists()
    assert result.status == "done"


def test_a_scout_can_offer_read_only_spawns():
    from heare.reactive.agent.subagent import ReadOnlyTools

    seen: list[tuple[list[str], str]] = []

    async def spawn(briefs, role):
        seen.append((briefs, role))
        return "child answer"

    tools = ReadOnlyTools(_Box(), spawn=spawn)
    verbs = tools.verbs()
    assert {"subagent", "scouts"} <= set(verbs)
    assert asyncio.run(verbs["subagent"][1]({"brief": "dig", "role": "reviewer"})) == "child answer"
    assert seen == [(["dig"], "reviewer")]
    assert ReadOnlyTools(_Box()).verbs().keys() == {"read_file"}


@pytest.mark.asyncio
async def test_a_scout_spawns_one_child_and_the_tree_keeps_depth(monkeypatch, tmp_path):
    from heare.reactive.agent.run_store import RunStore
    from heare.reactive.agent.subagent import run_child

    class _Settings:
        deepseek_api_key = "test"
        llm_provider = "deepseek"

    calls = 0

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal calls
        calls += 1
        if calls == 1:
            yield {"type": "tool_call", "id": "c1", "name": "subagent",
                   "arguments": '{"brief": "dig deeper", "role": "scout"}'}
        else:
            yield {"type": "delta", "text": f"answer {calls}"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    store = RunStore(tmp_path / "runs.sqlite")
    from heare.reactive.agent.contracts import Budget, TaskBrief

    result = await run_child(
        _Settings(), _Box(),
        TaskBrief(role="scout", goal="find add", parent_run_id="root",
                  budget=Budget(steps=6)),
        store=store, run_id="parent-1", depth=1, root_run_id="root",
    )

    assert result.summary == "answer 3"
    parent = store.get("parent-1")
    children = store.children("parent-1")
    assert parent is not None and parent.depth == 1 and parent.root_run_id == "root"
    assert len(children) == 1
    assert children[0].role == "scout" and children[0].depth == 2
    assert children[0].root_run_id == "root"


@pytest.mark.asyncio
async def test_a_spent_tree_budget_refuses_before_the_model(monkeypatch, tmp_path):
    from heare.reactive.agent.contracts import Budget, TaskBrief
    from heare.reactive.agent.run_store import RunStore
    from heare.reactive.agent.subagent import run_child

    class _Settings:
        deepseek_api_key = "test"
        llm_provider = "deepseek"

    async def forbidden(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        raise AssertionError("the model must not run when the budget is spent")
        yield {}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", forbidden)
    store = RunStore(tmp_path / "runs.sqlite")
    store.ensure_root("root", steps=1, runs=1)
    result = await run_child(
        _Settings(), _Box(),
        TaskBrief(role="scout", goal="find add", parent_run_id="root",
                  budget=Budget(steps=6)),
        store=store, depth=1, root_run_id="root",
    )
    assert result.status == "failed" and "budget is spent" in result.summary


@pytest.mark.asyncio
async def test_a_duplicate_scout_question_reuses_the_finished_answer(monkeypatch, tmp_path):
    from heare.reactive.agent.contracts import Budget, TaskBrief
    from heare.reactive.agent.run_store import RunStore
    from heare.reactive.agent.subagent import run_child

    class _Settings:
        deepseek_api_key = "test"
        llm_provider = "deepseek"

    calls = 0

    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        nonlocal calls
        calls += 1
        yield {"type": "delta", "text": "found add"}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    store = RunStore(tmp_path / "runs.sqlite")
    brief = TaskBrief(role="scout", goal="find add", parent_run_id="root",
                      budget=Budget(steps=6))

    first = await run_child(_Settings(), _Box(), brief, store=store,
                            run_id="s1", depth=1, root_run_id="root")
    second = await run_child(_Settings(), _Box(), brief, store=store,
                             run_id="s2", depth=1, root_run_id="root")

    assert first.summary == second.summary == "found add"
    assert calls == 1
    assert store.get("s2") is None


@pytest.mark.asyncio
async def test_a_scout_reads_only_inside_its_root(tmp_path):
    from heare.reactive.agent.subagent import ReadOnlyTools

    (tmp_path / "alpha.py").write_text("alpha_marker = 1\n")
    secret = tmp_path.parent / "outside.txt"
    secret.write_text("nope\n")
    (tmp_path / "link").symlink_to(secret)

    tools = ReadOnlyTools(_Box(), root=tmp_path)
    read = tools.verbs()["read_file"][1]

    assert "outside" in await read({"path": "/etc/passwd"})
    assert "outside" in await read({"path": "../outside.txt"})
    assert "outside" in await read({"path": "link"})
    assert await read({"path": "alpha.py"}) == "ok"


@pytest.mark.asyncio
async def test_a_worker_reads_only_inside_its_worktree(tmp_path):
    from heare.reactive.agent.subagent import WorkspaceTools

    class _Box:
        def verbs(self):
            async def run(args):
                return "done"

            schema = {"type": "function", "function": {"name": "none"}}
            return {
                "read_file": (schema, run),
                "write_file": (schema, run),
            }

        def read_only(self, name): return name == "read_file"
        def acknowledging(self): return set()

    root = tmp_path / "tree"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("nope\n")
    (root / "calc.py").write_text("x = 1\n")

    asked = []

    async def approve(name, args):
        asked.append(name)
        return True, ""

    tools = WorkspaceTools(_Box(), root, approve=approve)
    read = tools.verbs()["read_file"][1]

    # A read outside the worktree is refused, not approved.
    assert "refused" in await read({"path": "../secret.txt"})
    assert "refused" in await read({"path": "/etc/passwd"})
    assert asked == []
    assert await read({"path": "calc.py"}) == "done"


def test_a_work_repo_must_be_a_real_git_work_tree(tmp_path):
    import subprocess

    from heare.reactive.agent.subagent import repo_path

    for refused in ("/", str(Path.home()), str(tmp_path / "missing")):
        with pytest.raises(ValueError):
            repo_path(refused)

    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(ValueError):
        repo_path(str(plain))

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
    sub = repo / "pkg"
    sub.mkdir()
    # A subfolder is canonicalised to the one work tree a worker may enter.
    assert repo_path(str(sub)) == repo.resolve()


@pytest.mark.asyncio
async def test_a_scout_root_reaches_its_read_tools(monkeypatch, tmp_path):
    async def fake_stream(messages, cfg, *, tools=None, temperature=0.7, timeout=60.0):
        said = "\n".join(str(message.get("content") or "") for message in messages)
        if "outside" in said:
            yield {"type": "delta", "text": "refused"}
            return
        yield {"type": "tool_call", "id": "c1", "name": "read_file",
               "arguments": '{"path": "/etc/passwd"}'}

    monkeypatch.setattr("heare.reactive.agent.loop.stream_chat_events", fake_stream)
    box = _Box()
    answer = await run_read_only(
        type("_S", (), {"deepseek_api_key": "t", "llm_provider": "deepseek"})(),
        box, "read the host", root=str(tmp_path))

    assert answer == "refused"
    assert box.calls == []  # the hand never saw the path


@pytest.mark.asyncio
async def test_a_read_without_a_path_stays_in_the_root(tmp_path):
    from heare.reactive.agent.subagent import ReadOnlyTools

    seen: list[dict] = []

    class _Box:
        def verbs(self):
            async def grep(args):
                seen.append(dict(args))
                return "ok"

            return {"grep": ({"type": "function", "function": {"name": "grep"}}, grep)}

        def read_only(self, name): return True
        def acknowledging(self): return set()

    tools = ReadOnlyTools(_Box(), root=tmp_path)

    assert await tools.verbs()["grep"][1]({}) == "ok"
    # The hand's own default is the home folder; here it is the root.
    assert seen[0]["path"] == str(tmp_path.resolve())


def test_root_args_sets_the_skill_default_when_the_model_names_a_wrong_key(tmp_path):
    from heare.reactive.agent.jail import root_args

    # list_dir defaults to `path`, but the model named `cwd`: the re-rooted
    # cwd must not stop `path` from being pinned to the root, or list_dir
    # would fall back to the home folder.
    got = root_args(tmp_path, {"cwd": "."}, "list_dir")
    assert got["path"] == str(tmp_path.resolve())
    assert got["cwd"] == str(tmp_path.resolve())


def test_root_args_keeps_the_skill_key_when_the_model_supplied_it(tmp_path):
    from heare.reactive.agent.jail import root_args

    got = root_args(tmp_path, {"cwd": "sub"}, "run")
    assert got["cwd"] == str((tmp_path / "sub").resolve())
    assert "path" not in got


def test_worker_executor_defaults_to_native():
    from types import SimpleNamespace

    from heare.reactive.agent.subagent import _worker_executor

    assert _worker_executor(SimpleNamespace()) == "native"
    assert _worker_executor(SimpleNamespace(worker_executor="omp")) == "omp"


@pytest.mark.asyncio
async def test_steer_reaches_the_running_omp_worker():
    import asyncio

    from heare.reactive.agent.subagent import _pump_control

    class _FakeOmp:
        def __init__(self):
            self.steered: list[str] = []
            self.followed: list[str] = []

        def steer(self, text):
            self.steered.append(text)

        def follow_up(self, text):
            self.followed.append(text)

    worker = _FakeOmp()
    steer_q: asyncio.Queue[str] = asyncio.Queue()
    follow_q: asyncio.Queue[str] = asyncio.Queue()
    steer_q.put_nowait("focus beta.py")
    follow_q.put_nowait("check the tests too")

    task = asyncio.create_task(_pump_control(worker, steer_q, follow_q))
    await asyncio.sleep(0.1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert worker.steered == ["focus beta.py"]
    assert worker.followed == ["check the tests too"]


@pytest.mark.asyncio
async def test_a_worker_can_hand_the_coding_to_omp(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace

    from heare.reactive.agent.contracts import TaskBrief
    from heare.reactive.agent.subagent import run_worker

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "trunk"], cwd=repo, check=True)
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=E", "-c", "user.email=e@e",
                    "commit", "-q", "-m", "seed"], cwd=repo, check=True)

    class _FakeOmp:
        def __init__(self, task, worktree, **kwargs):
            self.worktree = worktree

        async def start(self):
            (self.worktree / "calc.py").write_text(
                "def add(a, b):\n    return a + b\n")

        async def events(self):
            yield {"type": "result", "status": "completed"}
            yield {"type": "settled"}

    monkeypatch.setattr("heare.reactive.agent.subagent.OmpWorker", _FakeOmp)
    settings = SimpleNamespace(worker_executor="omp", deepseek_api_key="test")

    result = await run_worker(
        settings, None,
        TaskBrief(role="worker", goal="make add return the sum"),
        str(repo),
    )

    assert result.status == "done"
    assert result.commit
    assert any(f["file"] == "calc.py" for f in result.files)


@pytest.mark.asyncio
async def test_a_worker_answers_an_omp_form(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace

    from heare.reactive.agent.contracts import TaskBrief
    from heare.reactive.agent.subagent import run_worker

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "trunk"], cwd=repo, check=True)
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=E", "-c", "user.email=e@e",
                    "commit", "-q", "-m", "seed"], cwd=repo, check=True)

    calls = {"answers": [], "cancels": []}

    class _FakeOmp:
        def __init__(self, task, worktree, **kwargs):
            pass

        async def start(self):
            pass

        async def events(self):
            yield {"type": "form", "id": "f1",
                   "html": "<form><input name=choice></form>"}
            yield {"type": "result", "status": "completed"}
            yield {"type": "settled"}

        def answer_form(self, form_id, data):
            calls["answers"].append((form_id, data))

        def cancel_form(self, form_id):
            calls["cancels"].append(form_id)

    monkeypatch.setattr("heare.reactive.agent.subagent.OmpWorker", _FakeOmp)
    settings = SimpleNamespace(worker_executor="omp", deepseek_api_key="test")

    async def ask(html):
        assert html == "<form><input name=choice></form>"
        return {"choice": "x"}

    result = await run_worker(
        settings, None,
        TaskBrief(role="worker", goal="make add return the sum"),
        str(repo),
        ask=ask,
    )

    assert result.status == "done"
    assert calls["answers"] == [("f1", {"choice": "x"})]
    assert calls["cancels"] == []


@pytest.mark.asyncio
async def test_a_worker_cancels_an_omp_form_when_ask_is_absent(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace

    from heare.reactive.agent.contracts import TaskBrief
    from heare.reactive.agent.subagent import run_worker

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "trunk"], cwd=repo, check=True)
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=E", "-c", "user.email=e@e",
                    "commit", "-q", "-m", "seed"], cwd=repo, check=True)

    calls = {"answers": [], "cancels": []}

    class _FakeOmp:
        def __init__(self, task, worktree, **kwargs):
            pass

        async def start(self):
            pass

        async def events(self):
            yield {"type": "form", "id": "f1",
                   "html": "<form><input name=choice></form>"}
            yield {"type": "result", "status": "completed"}
            yield {"type": "settled"}

        def answer_form(self, form_id, data):
            calls["answers"].append((form_id, data))

        def cancel_form(self, form_id):
            calls["cancels"].append(form_id)

    monkeypatch.setattr("heare.reactive.agent.subagent.OmpWorker", _FakeOmp)
    settings = SimpleNamespace(worker_executor="omp", deepseek_api_key="test")

    result = await run_worker(
        settings, None,
        TaskBrief(role="worker", goal="make add return the sum"),
        str(repo),
    )

    assert result.status == "done"
    assert calls["answers"] == []
    assert calls["cancels"] == ["f1"]
