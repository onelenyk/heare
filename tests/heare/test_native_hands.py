"""The coding hands: write_file, edit_file, apply_patch, glob, and git_diff."""

from __future__ import annotations

import subprocess

from heare import native_hands


async def _skill(name: str, **args):
    return await native_hands.run_direct_skill(args, name)


def _git(tmp_path, *argv):
    return subprocess.run(["git", *argv], cwd=tmp_path, check=True,
                          capture_output=True, text=True)


def _make_repo(tmp_path) -> None:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")


PATCH = """diff --git a/hello.txt b/hello.txt
--- a/hello.txt
+++ b/hello.txt
@@ -1 +1 @@
-old
+new
"""


async def test_write_file_creates_parents_and_replaces(tmp_path):
    target = tmp_path / "a" / "b" / "hello.txt"
    ok, said = await _skill("write_file", path=str(target), content="one\ntwo\n")
    assert ok is True
    assert "Wrote" in said and "2 lines" in said
    assert target.read_text() == "one\ntwo\n"
    ok, _ = await _skill("write_file", path=str(target), content="new\n")
    assert ok is True
    assert target.read_text() == "new\n"
    assert [p.name for p in target.parent.iterdir()] == ["hello.txt"]


async def test_write_file_refuses_over_two_mb(tmp_path):
    target = tmp_path / "big.txt"
    huge = "x" * (native_hands.WRITE_BYTES + 1)
    ok, said = await _skill("write_file", path=str(target), content=huge)
    assert ok is False
    assert said.startswith("Failed:") and "limit" in said
    assert not target.exists()


async def test_write_file_needs_a_path():
    ok, said = await _skill("write_file", content="x")
    assert ok is False and said.startswith("Failed: no path")


async def test_edit_file_replaces_exact_text(tmp_path):
    target = tmp_path / "f.txt"
    target.write_text("alpha beta gamma\n")
    ok, said = await _skill("edit_file", path=str(target), old="beta", new="BETA")
    assert ok is True
    assert "Replaced 1 occurrence" in said
    assert target.read_text() == "alpha BETA gamma\n"


async def test_edit_file_missing_text_changes_nothing(tmp_path):
    target = tmp_path / "f.txt"
    target.write_text("alpha beta\n")
    before = target.read_text()
    ok, said = await _skill("edit_file", path=str(target), old="nope", new="x")
    assert ok is False
    assert "not found" in said
    assert target.read_text() == before


async def test_edit_file_ambiguous_text_changes_nothing(tmp_path):
    target = tmp_path / "f.txt"
    target.write_text("x x\n")
    before = target.read_text()
    ok, said = await _skill("edit_file", path=str(target), old="x", new="y")
    assert ok is False
    assert "found 2 times" in said and "count is 1" in said
    assert target.read_text() == before


async def test_edit_file_count_allows_repeats(tmp_path):
    target = tmp_path / "f.txt"
    target.write_text("x x\n")
    ok, said = await _skill("edit_file", path=str(target), old="x", new="y", count=2)
    assert ok is True
    assert "Replaced 2 occurrence" in said
    assert target.read_text() == "y y\n"


async def test_edit_file_needs_old_text(tmp_path):
    target = tmp_path / "f.txt"
    target.write_text("x\n")
    ok, said = await _skill("edit_file", path=str(target), old="", new="y")
    assert ok is False and said.startswith("Failed: old text is empty")


async def test_glob_returns_relative_paths_and_skips_deps(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("")
    (tmp_path / "pkg" / "b.txt").write_text("")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "c.py").write_text("")
    ok, said = await _skill("glob", pattern="**/*.py", path=str(tmp_path))
    assert ok is True
    assert "pkg/a.py" in said
    assert "c.py" not in said


async def test_glob_limit_is_said(tmp_path):
    for index in range(5):
        (tmp_path / f"f{index}.txt").write_text("")
    ok, said = await _skill("glob", pattern="*.txt", path=str(tmp_path), limit=3)
    assert ok is True
    assert "limit 3" in said
    assert len(said.splitlines()) == 4


async def test_glob_needs_a_pattern(tmp_path):
    ok, said = await _skill("glob", path=str(tmp_path))
    assert ok is False and said.startswith("Failed: no pattern")


async def test_apply_patch_changes_a_tracked_file(tmp_path):
    _make_repo(tmp_path)
    target = tmp_path / "hello.txt"
    target.write_text("old\n")
    _git(tmp_path, "add", "hello.txt")
    ok, said = await _skill("apply_patch", patch=PATCH, cwd=str(tmp_path))
    assert ok is True, said
    assert target.read_text() == "new\n"


async def test_apply_patch_rejects_a_bad_patch(tmp_path):
    _make_repo(tmp_path)
    ok, said = await _skill("apply_patch", patch="not a patch", cwd=str(tmp_path))
    assert ok is False
    assert said.startswith("Failed: git apply")


async def test_apply_patch_outside_a_repo_is_clean(tmp_path):
    (tmp_path / "hello.txt").write_text("old\n")
    ok, said = await _skill("apply_patch", patch=PATCH, cwd=str(tmp_path))
    assert ok is False
    assert "not a git repository" in said
    assert (tmp_path / "hello.txt").read_text() == "old\n"


async def test_git_diff_outside_a_repo_is_clean(tmp_path):
    ok, said = await _skill("git_diff", cwd=str(tmp_path))
    assert ok is False
    assert "not a git repository" in said


async def test_git_diff_shows_changes_and_untracked(tmp_path):
    _make_repo(tmp_path)
    tracked = tmp_path / "tracked.txt"
    tracked.write_text("old\n")
    _git(tmp_path, "add", "tracked.txt")
    _git(tmp_path, "commit", "-qm", "first")
    tracked.write_text("new\n")
    (tmp_path / "fresh.txt").write_text("hi\n")
    ok, said = await _skill("git_diff", cwd=str(tmp_path))
    assert ok is True
    assert "tracked.txt" in said and "fresh.txt" in said
    assert "-old" in said and "+new" in said


async def test_git_diff_works_before_the_first_commit(tmp_path):
    _make_repo(tmp_path)
    (tmp_path / "fresh.txt").write_text("hi\n")
    ok, said = await _skill("git_diff", cwd=str(tmp_path))
    assert ok is True
    assert "fresh.txt" in said


def test_exec_skills_advertise_120s_within_and_pass_skills_checked():
    from heare.api import skills

    checked = {s["name"]: s for s in skills.checked(native_hands._NATIVE_SKILLS)}
    assert checked["run"]["within"] == 120.0
    assert checked["verify"]["within"] == 120.0
    assert checked["execute_code"]["within"] == 60.0
    assert checked["execute_code"]["tier"] == "exec"
    assert checked["execute_code"]["approval"] == "brain"


async def test_execute_code_runs_python_and_captures_stdout(tmp_path, monkeypatch):
    (tmp_path / "data.txt").write_text("42\n")
    ok, said = await _skill(
        "execute_code",
        code="from pathlib import Path; print('val=' + Path('data.txt').read_text().strip())",
        cwd=str(tmp_path),
    )
    assert ok is True
    assert "exit 0" in said
    assert "val=42" in said

    monkeypatch.chdir(tmp_path)
    ok_def, said_def = await _skill("execute_code", code="print(open('data.txt').read().strip())")
    assert ok_def is True
    assert "42" in said_def


async def test_execute_code_handles_syntax_error_and_nonzero_exit(tmp_path):
    ok, said = await _skill("execute_code", code="def broken(:", cwd=str(tmp_path))
    assert ok is False
    assert "exit 1" in said
    assert "SyntaxError" in said

    ok2, said2 = await _skill("execute_code", code="import sys; sys.exit(3)", cwd=str(tmp_path))
    assert ok2 is False
    assert "exit 3" in said2


async def test_execute_code_rejects_restricted_cwd(tmp_path):
    secret_dir = tmp_path / ".ssh"
    secret_dir.mkdir()
    ok, said = await _skill("execute_code", code="print('hi')", cwd=str(secret_dir))
    assert ok is False
    assert "restricted" in said

    ok2, said2 = await _skill("execute_code", code="print('hi')", cwd="~/.heare/memory")
    assert ok2 is False
    assert "restricted" in said2

    ok3, said3 = await _skill("execute_code", code="print('hi')", cwd="rm -rf /")
    assert ok3 is False
    assert "restricted" in said3


async def test_execute_code_validates_empty_code_and_missing_cwd(tmp_path):
    ok, said = await _skill("execute_code", code="   ", cwd=str(tmp_path))
    assert ok is False
    assert said.startswith("Failed: no code")

    ok2, said2 = await _skill("execute_code", code="print(1)", cwd=str(tmp_path / "missing"))
    assert ok2 is False
    assert "no such folder" in said2
