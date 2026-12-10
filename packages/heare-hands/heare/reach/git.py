"""What git says changed, and how to put exactly those changes back.

Kept apart from the omp runner so a body that has only native hands can
show and undo a diff without pulling the CLI agent in.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

_NOISE = re.compile(
    r"(^|/)(__pycache__|node_modules|\.venv|venv|\.git|\.mypy_cache|"
    r"\.pytest_cache|\.ruff_cache|\.idea)(/|$)|\.(?:pyc|pyo|so|dylib)$"
)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, text=True, timeout=10,
    )


def git_changes(cwd: Path) -> list[dict]:
    """One entry per changed file: staged, unstaged, and untracked."""
    try:
        inside = _git(cwd, "rev-parse", "--is-inside-work-tree")
        if inside.returncode != 0:
            return []
        files: dict[str, dict] = {}

        def collect(stat_args: tuple[str, ...], patch_args: tuple[str, ...]) -> None:
            stat = _git(cwd, *stat_args)
            if stat.returncode != 0:
                return
            for line in stat.stdout.splitlines():
                added, removed, path = (line.split("\t") + ["", "", ""])[:3]
                if not path or _NOISE.search(path):
                    continue
                patch = _git(cwd, *patch_args, "--", path).stdout
                found = files.setdefault(path, {
                    "file": path, "additions": 0, "deletions": 0, "patch": "",
                })
                found["additions"] += int(added) if added.isdigit() else 0
                found["deletions"] += int(removed) if removed.isdigit() else 0
                found["patch"] += patch

        collect(("diff", "--numstat", "--", ":/"), ("diff", "--"))
        collect(("diff", "--cached", "--numstat", "--", ":/"),
                ("diff", "--cached", "--"))
        untracked = _git(cwd, "ls-files", "--others", "--exclude-standard", "--", ":/")
        if untracked.returncode == 0:
            for path in untracked.stdout.splitlines():
                if not path or _NOISE.search(path):
                    continue
                num = _git(cwd, "diff", "--no-index", "--numstat", "--", "/dev/null", path)
                added = 0
                if num.stdout:
                    first = (num.stdout.splitlines()[0].split("\t") + [""])[0]
                    added = int(first) if first.isdigit() else 0
                patch = _git(cwd, "diff", "--no-index", "--", "/dev/null", path).stdout
                files[path] = {
                    "file": path, "additions": added, "deletions": 0, "patch": patch,
                }
        return list(files.values())
    except (OSError, subprocess.SubprocessError):
        return []


def revert_changes(cwd: Path, files: list[dict]) -> tuple[bool, str]:
    """Undo exactly the patches shown, or say why git refused."""
    patch = "".join(str(item.get("patch") or "") for item in files)
    if not patch.strip():
        return False, "there is no patch to undo."
    try:
        process = subprocess.run(
            ["git", "-C", str(cwd), "apply", "-R", "--whitespace=nowarn", "-"],
            input=patch.encode("utf-8"), capture_output=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    if process.returncode != 0:
        said = (process.stdout + process.stderr).decode("utf-8", "replace")
        return False, said[-1000:] or "git apply failed."
    return True, ""
