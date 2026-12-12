"""The merge gate: a reviewed SHA, a check on the merge, a guarded branch move."""

from __future__ import annotations

import subprocess
from pathlib import Path

from heare.reactive.agent.merge_queue import MergeGate, run_merge
from heare.reactive.agent.run_store import RunStore


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return done


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "trunk")
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=Eval", "-c", "user.email=eval@example.com",
         "commit", "-q", "-m", "seed")
    _git(repo, "branch", "release")
    return repo


def _feature(tmp_path: Path, repo: Path, *, path: str = "calc.py",
             content: str = "def add(a, b):\n    return a + b\n") -> str:
    branch = "feature-" + path.replace("/", "-").replace(".", "").replace("_", "-")
    tree = tmp_path / branch
    _git(repo, "worktree", "add", "-q", "-b", branch, str(tree), "trunk")
    target = tree / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    _git(tree, "add", "-A")
    _git(tree, "-c", "user.name=Eval", "-c", "user.email=eval@example.com",
         "commit", "-q", "-m", "fix add")
    sha = _git(tree, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "worktree", "remove", "--force", str(tree))
    return sha


def _release(repo: Path) -> str:
    return _git(repo, "rev-parse", "refs/heads/release").stdout.strip()


def test_a_reviewed_commit_merges_only_after_the_check_runs_on_the_merge(tmp_path):
    repo = _repo(tmp_path)
    before = _release(repo)
    sha = _feature(tmp_path, repo)

    result = MergeGate(repo, "release",
                       "grep -q 'return a + b' calc.py").attempt(sha)

    assert result.status == "merged"
    assert result.sha == sha and result.previous == before
    assert _release(repo) == result.merge_sha
    parents = _git(repo, "rev-list", "--parents", "-n1", result.merge_sha).stdout.split()
    assert len(parents) == 3  # the merge commit has two parents
    assert "return a + b" in _git(repo, "show", "release:calc.py").stdout


def test_a_failing_check_leaves_the_branch_alone(tmp_path):
    repo = _repo(tmp_path)
    before = _release(repo)
    sha = _feature(tmp_path, repo)

    result = MergeGate(repo, "release", "exit 3").attempt(sha)

    assert result.status == "test-failed"
    assert "3" in result.check_tail or result.check_tail == ""
    assert _release(repo) == before


def test_a_conflict_does_not_move_the_branch(tmp_path):
    repo = _repo(tmp_path)
    sha = _feature(tmp_path, repo)
    # Move release with a competing change to the same line.
    tree = tmp_path / "release-tree"
    _git(repo, "worktree", "add", "-q", "--detach", str(tree), "release")
    (tree / "calc.py").write_text("def add(a, b):\n    return a * b\n")
    _git(tree, "add", "-A")
    _git(tree, "-c", "user.name=Eval", "-c", "user.email=eval@example.com",
         "commit", "-q", "-m", "multiply")
    moved = _git(tree, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "worktree", "remove", "--force", str(tree))
    _git(repo, "update-ref", "refs/heads/release", moved)

    result = MergeGate(repo, "release", "true").attempt(sha)

    assert result.status == "conflict"
    assert _release(repo) == moved


def test_a_secret_or_a_deploy_file_always_waits_for_the_person(tmp_path):
    repo = _repo(tmp_path)
    before = _release(repo)
    secret = _feature(tmp_path, repo, path=".env", content="TOKEN=1\n")
    deploy = _feature(tmp_path, repo, path=".github/workflows/ci.yml",
                      content="on: push\n")

    for sha in (secret, deploy):
        result = MergeGate(repo, "release", "true").attempt(sha)
        assert result.status == "human"
        assert _release(repo) == before


def test_a_clean_checked_out_branch_is_merged_and_the_checkout_follows(tmp_path):
    repo = _repo(tmp_path)
    before = _release(repo)
    sha = _feature(tmp_path, repo)
    (repo / "notes.txt").write_text("mine\n")  # untracked and not in the merge

    result = MergeGate(repo, "trunk", "grep -q 'return a + b' calc.py").attempt(sha)

    assert result.status == "merged"
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == result.merge_sha
    assert "return a + b" in (repo / "calc.py").read_text()
    assert (repo / "notes.txt").read_text() == "mine\n"  # untracked is kept
    assert before != result.merge_sha


def test_a_dirty_checkout_waits_for_the_person(tmp_path):
    repo = _repo(tmp_path)
    before = _release(repo)
    sha = _feature(tmp_path, repo)
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b  # mine\n")

    result = MergeGate(repo, "trunk", "true").attempt(sha)

    assert result.status == "human"
    assert "local changes" in result.reason
    assert _release(repo) == before
    assert "mine" in (repo / "calc.py").read_text()


def test_an_untracked_file_in_the_way_waits_for_the_person(tmp_path):
    repo = _repo(tmp_path)
    before = _release(repo)
    sha = _feature(tmp_path, repo, path="new.py", content="print('new')\n")
    (repo / "new.py").write_text("print('mine')\n")

    result = MergeGate(repo, "trunk", "true").attempt(sha)

    assert result.status == "human"
    assert "untracked" in result.reason
    assert _release(repo) == before
    assert (repo / "new.py").read_text() == "print('mine')\n"


def test_rollback_also_moves_a_clean_checkout_back(tmp_path):
    repo = _repo(tmp_path)
    before = _release(repo)
    sha = _feature(tmp_path, repo)
    gate = MergeGate(repo, "trunk", "true")
    merged = gate.attempt(sha)
    assert merged.status == "merged"
    assert (repo / "calc.py").read_text().endswith("return a + b\n")

    back = gate.rollback(merged.merge_sha, merged.previous)

    assert back.merged
    assert _release(repo) == before
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == before
    assert (repo / "calc.py").read_text().endswith("return a - b\n")


def test_rollback_moves_back_only_from_the_merge_that_landed(tmp_path):
    repo = _repo(tmp_path)
    before = _release(repo)
    sha = _feature(tmp_path, repo)
    gate = MergeGate(repo, "release", "true")
    merged = gate.attempt(sha)
    assert merged.status == "merged"

    back = gate.rollback(merged.merge_sha, merged.previous)
    assert back.merged and _release(repo) == before

    again = gate.rollback(merged.merge_sha, merged.previous)
    assert again.status == "moved"


async def test_a_merge_attempt_is_recorded_in_the_run_tree(tmp_path):
    repo = _repo(tmp_path)
    sha = _feature(tmp_path, repo)
    store = RunStore(tmp_path / "runs.sqlite")
    seen: list[int] = []
    store._notify = lambda: seen.append(1)

    result = await run_merge(MergeGate(repo, "release", "true"), sha,
                             store=store, parent_run_id="root")

    assert result.merged
    rows = store.children("root")
    assert len(rows) == 1 and rows[0].role == "merge" and rows[0].state == "done"
    assert rows[0].result["status"] == "merged"
    assert seen  # the page was told


def test_build_and_agent_configuration_files_wait_for_the_person(tmp_path):
    repo = _repo(tmp_path)
    before = _release(repo)
    for path, content in (
        (".gitattributes", "*.py filter=worker\n"),
        ("pyproject.toml", "[project]\nname = 'worker'\n"),
        ("Makefile", "test:\n\ttrue\n"),
    ):
        sha = _feature(tmp_path, repo, path=path, content=content)
        result = MergeGate(repo, "release", "true").attempt(sha)
        assert result.status == "human", path
        assert _release(repo) == before


def test_a_gitlab_ci_or_jenkinsfile_waits_for_the_person(tmp_path):
    repo = _repo(tmp_path)
    before = _release(repo)
    for path, content in (
        (".gitlab-ci.yml", "deploy:\n  script: true\n"),
        ("Jenkinsfile", "pipeline { agent any; stages { stage('x') { steps { true } } } }\n"),
    ):
        sha = _feature(tmp_path, repo, path=path, content=content)
        result = MergeGate(repo, "release", "true").attempt(sha)
        assert result.status == "human", path
        assert _release(repo) == before


def test_a_worker_merge_driver_does_not_run_during_the_gate(tmp_path):
    repo = _repo(tmp_path)
    marker = tmp_path / "driver-ran"
    # A worker-controlled merge driver for *.x in the shared config.
    _git(repo, "config", "merge.evil.driver", f"sh -c 'touch {marker}; exit 0'")

    # data.x exists on the base, and *.x is routed to the evil driver.
    (repo / "data.x").write_text("base\n")
    (repo / ".gitattributes").write_text("*.x merge=evil\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=Eval", "-c", "user.email=eval@example.com",
         "commit", "-q", "-m", "base x")
    base = _git(repo, "rev-parse", "HEAD").stdout.strip()

    # A feature that edits data.x.
    tree = tmp_path / "feature-tree"
    _git(repo, "worktree", "add", "-q", "-b", "feature", str(tree), base)
    (tree / "data.x").write_text("feature\n")
    _git(tree, "add", "-A")
    _git(tree, "-c", "user.name=Eval", "-c", "user.email=eval@example.com",
         "commit", "-q", "-m", "feature x")
    sha = _git(tree, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "worktree", "remove", "--force", str(tree))

    # The release side edits data.x too, so the merge must join the two.
    (repo / "data.x").write_text("release\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=Eval", "-c", "user.email=eval@example.com",
         "commit", "-q", "-m", "release x")
    _git(repo, "update-ref", "refs/heads/release",
         _git(repo, "rev-parse", "HEAD").stdout.strip())

    MergeGate(repo, "release", "true").attempt(sha)

    assert not marker.exists()


def test_a_worker_merge_driver_and_textconv_are_disabled(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "config", "merge.evil.driver", "sh -c 'touch marker'")
    _git(repo, "config", "diff.bin.textconv", "cat")

    overrides = MergeGate(repo, "trunk", "true")._filter_overrides()

    assert "merge.evil.driver=" in overrides
    assert "diff.bin.textconv=" in overrides


def test_a_worker_hook_does_not_run_during_the_merge(tmp_path):
    repo = _repo(tmp_path)
    sha = _feature(tmp_path, repo)
    marker = tmp_path / "hook-ran"
    hooks = repo / ".git" / "hooks"
    for name in ("pre-commit", "pre-merge-commit"):
        hook = hooks / name
        hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        hook.chmod(0o755)

    result = MergeGate(repo, "release", "true").attempt(sha)

    assert result.status == "merged"
    assert not marker.exists()


def test_a_worker_filter_does_not_run_during_the_merge(tmp_path):
    repo = _repo(tmp_path)
    (repo / ".gitattributes").write_text("*.py filter=worker\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=Eval", "-c", "user.email=eval@example.com",
         "commit", "-q", "-m", "attributes")
    sha = _feature(tmp_path, repo)
    marker = tmp_path / "filter-ran"
    _git(repo, "config", "filter.worker.smudge", f"sh -c 'touch {marker}; cat'")
    _git(repo, "config", "filter.worker.clean", "cat")

    result = MergeGate(repo, "release", "true").attempt(sha)

    assert result.status == "merged"
    assert not marker.exists()


def test_the_check_cannot_see_the_service_environment(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    sha = _feature(tmp_path, repo)
    marker = tmp_path / "leaked.txt"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-secret-value")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "12345:abcdef")

    result = MergeGate(
        repo, "release",
        f'printenv DEEPSEEK_API_KEY TELEGRAM_BOT_TOKEN > "{marker}" 2>/dev/null || true',
    ).attempt(sha)

    assert result.status == "merged"
    assert marker.read_text().strip() == ""


def test_rollback_refuses_a_previous_that_is_not_the_merge_parent(tmp_path):
    repo = _repo(tmp_path)
    sha = _feature(tmp_path, repo)
    gate = MergeGate(repo, "release", "true")
    merged = gate.attempt(sha)
    assert merged.status == "merged"

    back = gate.rollback(merged.merge_sha, merged.sha)

    assert back.status == "error"
    assert "first parent" in back.reason
    assert _release(repo) == merged.merge_sha


def test_rollback_refuses_an_ordinary_commit(tmp_path):
    repo = _repo(tmp_path)
    before = _release(repo)
    sha = _feature(tmp_path, repo)

    back = MergeGate(repo, "release", "true").rollback(sha, before)

    assert back.status == "error"
    assert "not a merge commit" in back.reason
    assert _release(repo) == before


def test_the_tool_refuses_a_review_of_another_sha():
    import asyncio
    from types import SimpleNamespace

    from heare.reactive.tools.merge import _merge

    answer = asyncio.run(_merge(
        {"repo": "/tmp/x", "sha": "a" * 40, "target": "main",
         "check": "true", "reviewed": "b" * 40},
        SimpleNamespace(merge=None),
    ))
    assert "names a different commit" in answer
