"""The merge gate: one reviewed commit, one check on the merge, one branch move.

A worker commits in its own worktree and hands back a SHA. A reviewer reads
that SHA's diff. The gate then merges the SHA into the target branch in a
disposable worktree, runs the project's check on the merge commit, and moves
the branch only when the ref still points where it did.

When the target is checked out, the checkout is moved too — but only if it is
clean and no untracked file sits where the merge adds one; otherwise the
merge waits for the person. What a person must always see: secret paths, and
the deploy surface.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from heare.core.forms import restricted
from heare.reactive.agent.run_store import Run, RunStore

_CHECK_TAIL = 4000
_SHA = re.compile(r"^[0-9a-f]{7,40}$")
_ALWAYS_HUMAN = (
    ".github/",
    ".gitattributes",
    ".gitlab-ci.yml",
    ".gitmodules",
    "docker/",
    "scripts/live.py",
    "scripts/release.py",
    "Makefile",
    "Dockerfile",
    "Jenkinsfile",
    "pyproject.toml",
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "uv.lock",
    "requirements",
    "compose",
    "docker-compose",
    "install.sh",
)
# Never let a worker's repository config run code during the gate.
_SAFE_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
}
# What a git call or the merge check may carry: a terminal's world, never the
# service's own keys. The check runs the worker's committed code, so every
# credential in the process env would be a channel out.
_RUN_ENV = ("HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "TERM",
            "PATH", "SHELL", "SSH_AUTH_SOCK")


def _safe_env() -> dict[str, str]:
    env = {name: os.environ[name] for name in _RUN_ENV if name in os.environ}
    env.setdefault("HOME", str(Path.home()))
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env.update(_SAFE_ENV)
    return env


@dataclass
class MergeResult:
    """What the gate did, and enough evidence for the page and the person."""

    status: str  # merged | human | conflict | test-failed | moved | error
    sha: str = ""
    merge_sha: str = ""
    previous: str = ""
    files: list[str] = field(default_factory=list)
    check_tail: str = ""
    reason: str = ""

    @property
    def merged(self) -> bool:
        return self.status == "merged"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def summary(self) -> str:
        if self.merged:
            return f"Merged {self.sha[:10]} into the branch as {self.merge_sha[:10]}."
        return f"Did not merge: {self.reason or self.status}."

    def report(self) -> str:
        if self.merged:
            tail = self.check_tail.strip().splitlines()
            said = f" ({tail[-1][:160]})" if tail else ""
            return (f"Merged {self.sha[:10]} as {self.merge_sha[:10]}; "
                    f"{len(self.files)} file(s), the check passed{said}. "
                    f"The previous head was {self.previous[:10]}.")
        tail = self.check_tail.strip().splitlines()
        said = f" Last line: {tail[-1][:200]}" if tail else ""
        return f"Did not merge: {self.reason or self.status}.{said}"


class MergeGate:
    """Merge one commit into one branch, with tests on the merge commit."""

    def __init__(self, repo: str | Path, target: str, check: str,
                 *, timeout: float = 300.0) -> None:
        self.repo = Path(repo).expanduser().resolve()
        self.target = target.strip()
        self.check = check.strip()
        self.timeout = max(1.0, float(timeout))
        self._safe_config = self._filter_overrides()

    def _filter_overrides(self) -> tuple[str, ...]:
        """Neutralise every local clean/smudge/process filter and every merge
        driver or textconv.

        A worker can write the shared .git/config. The merge commit must not
        run that worker's code while checking out files or merging them."""
        found = subprocess.run(
            ["git", "-C", str(self.repo), "config", "--local", "--get-regexp",
             r"^(filter\..*\.(smudge|clean|process|required)"
             r"|merge\..*\.driver|diff\..*\.textconv)$"],
            capture_output=True, text=True, timeout=30,
            env=_safe_env(),
        )
        flags: list[str] = []
        for line in found.stdout.splitlines():
            key = line.split(maxsplit=1)[0] if line.strip() else ""
            if key.endswith(".required"):
                flags.extend(["-c", f"{key}=false"])
            elif key.endswith((".process", ".driver", ".textconv")):
                flags.extend(["-c", f"{key}="])
            elif key.endswith((".smudge", ".clean")):
                flags.extend(["-c", f"{key}=cat"])
        return tuple(flags)

    def _git(self, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(cwd), "-c", "core.hooksPath=/dev/null",
             "-c", "core.fsmonitor=false", *self._safe_config, *args],
            capture_output=True, text=True, timeout=30,
            env=_safe_env(),
        )

    def _checked_out(self) -> str:
        """The worktree that has the target branch, if any."""
        listing = self._git(self.repo, "worktree", "list", "--porcelain")
        branch = f"refs/heads/{self.target}"
        current = ""
        for line in listing.stdout.splitlines():
            if line.startswith("worktree "):
                current = line[len("worktree "):]
            elif line.startswith("branch ") and line[len("branch "):] == branch:
                return current
        return ""

    def _human_files(self, files: list[str]) -> list[str]:
        found = []
        for path in files:
            if restricted(path) or path.startswith(_ALWAYS_HUMAN) or path in _ALWAYS_HUMAN:
                found.append(path)
        return found

    def _dirty(self, checkout: str) -> str:
        """The first change in a checkout that makes moving it unsafe."""
        status = self._git(Path(checkout), "status", "--porcelain")
        for line in status.stdout.splitlines():
            if line.strip() and not line.startswith("??"):
                return line.strip()
        return ""

    def _collisions(self, checkout: str, previous: str, merge_commit: str) -> list[str]:
        """Untracked files that the merge would land on top of."""
        changed = self._git(Path(checkout), "diff", "--name-only", previous, merge_commit)
        paths = [line for line in changed.stdout.splitlines() if line.strip()]
        if not paths:
            return []
        untracked = self._git(
            Path(checkout), "ls-files", "--others", "--exclude-standard", "--", *paths)
        return [line for line in untracked.stdout.splitlines() if line.strip()]

    def attempt(self, sha: str) -> MergeResult:
        """Merge *sha* into the target; nothing moves unless the check passes."""
        sha = sha.strip().lower()
        if not _SHA.fullmatch(sha):
            return MergeResult("error", reason="that is not a commit id")
        if not self.target or not self.check:
            return MergeResult("error", reason="a merge needs a branch and a check")

        inside = self._git(self.repo, "rev-parse", "--is-inside-work-tree")
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            return MergeResult("error", reason=f"not a git repository: {self.repo}")

        resolved = self._git(self.repo, "rev-parse", "--verify", f"{sha}^{{commit}}")
        if resolved.returncode != 0:
            return MergeResult("error", reason=f"no such commit: {sha}")
        sha = resolved.stdout.strip()

        target_ref = f"refs/heads/{self.target}"
        old = self._git(self.repo, "rev-parse", "--verify", target_ref)
        if old.returncode != 0:
            return MergeResult("error", reason=f"no branch named {self.target}")
        previous = old.stdout.strip()

        checked = self._checked_out()
        if checked:
            dirty = self._dirty(checked)
            if dirty:
                return MergeResult(
                    "human", sha=sha, previous=previous,
                    reason=(f"{self.target} is checked out at {checked} with local "
                            f"changes ({dirty}); merge it there by hand"),
                )

        parents = self._git(self.repo, "rev-list", "--parents", "-n1", sha).stdout.split()
        base = parents[1] if len(parents) > 1 else previous
        changed = self._git(self.repo, "diff", "--name-only", base, sha)
        if changed.returncode != 0:
            return MergeResult("error", sha=sha, previous=previous,
                               reason="could not read the diff")
        files = [line for line in changed.stdout.splitlines() if line.strip()]
        human = self._human_files(files)
        if human:
            return MergeResult(
                "human", sha=sha, previous=previous, files=files,
                reason="touches a secret or the deploy surface: " + ", ".join(human[:5]),
            )

        root = Path(tempfile.mkdtemp(prefix="heare-merge-"))
        tree = root / "tree"
        try:
            added = self._git(self.repo, "worktree", "add", "--detach", str(tree), previous)
            if added.returncode != 0:
                return MergeResult("error", sha=sha, previous=previous,
                                   reason=(added.stderr or added.stdout).strip())
            merged = self._git(tree, "merge", "--no-ff", "--no-commit", sha)
            if merged.returncode != 0:
                self._git(tree, "merge", "--abort")
                return MergeResult(
                    "conflict", sha=sha, previous=previous, files=files,
                    reason="the commit does not merge cleanly",
                    check_tail=(merged.stdout + merged.stderr)[-_CHECK_TAIL:],
                )

            checked_run = subprocess.run(
                self.check, shell=True, cwd=tree, capture_output=True, text=True,
                timeout=self.timeout,
                env={**_safe_env(),
                     "GIT_CONFIG_COUNT": "1",
                     "GIT_CONFIG_KEY_0": "core.hooksPath",
                     "GIT_CONFIG_VALUE_0": "/dev/null"},
            )
            tail = (checked_run.stdout + checked_run.stderr)[-_CHECK_TAIL:]
            if checked_run.returncode != 0:
                return MergeResult(
                    "test-failed", sha=sha, previous=previous, files=files,
                    reason="the check failed on the merge commit", check_tail=tail,
                )

            made = self._git(
                tree, "-c", "user.name=heare", "-c", "user.email=merge@heare.invalid",
                "commit", "-q", "--no-edit",
            )
            if made.returncode != 0:
                return MergeResult("error", sha=sha, previous=previous,
                                   reason=(made.stderr or made.stdout).strip())
            merge_commit = self._git(tree, "rev-parse", "HEAD").stdout.strip()

            if checked:
                dirty = self._dirty(checked)
                if dirty:
                    return MergeResult(
                        "human", sha=sha, merge_sha=merge_commit, previous=previous,
                        files=files,
                        reason=(f"{checked} changed while the check ran ({dirty}); "
                                "merge it there by hand"),
                    )
                collisions = self._collisions(checked, previous, merge_commit)
                if collisions:
                    return MergeResult(
                        "human", sha=sha, merge_sha=merge_commit, previous=previous,
                        files=files,
                        reason=("untracked files would be overwritten: "
                                + ", ".join(collisions[:5])),
                    )

            moved = self._git(
                self.repo, "update-ref", target_ref, merge_commit, previous)
            if moved.returncode != 0:
                return MergeResult(
                    "moved", sha=sha, merge_sha=merge_commit, previous=previous,
                    files=files, check_tail=tail,
                    reason=f"{self.target} moved while the check was running",
                )
            if checked:
                synced = self._git(Path(checked), "reset", "--hard", merge_commit)
                if synced.returncode != 0:
                    return MergeResult(
                        "error", sha=sha, merge_sha=merge_commit, previous=previous,
                        files=files, check_tail=tail,
                        reason=(f"{self.target} moved but {checked} could not follow: "
                                + (synced.stderr or synced.stdout).strip()[:200]),
                    )
            return MergeResult(
                "merged", sha=sha, merge_sha=merge_commit, previous=previous,
                files=files, check_tail=tail,
            )
        except subprocess.TimeoutExpired:
            return MergeResult("test-failed", sha=sha, previous=previous,
                               reason="the check ran too long")
        finally:
            self._git(self.repo, "worktree", "remove", "--force", str(tree))
            shutil.rmtree(root, ignore_errors=True)

    def rollback(self, merge_sha: str, previous: str) -> MergeResult:
        """Move the branch back, only if it still points at that merge and
        *previous* is the commit that merge actually replaced."""
        merge_sha = merge_sha.strip().lower()
        previous = previous.strip().lower()
        if not _SHA.fullmatch(merge_sha) or not _SHA.fullmatch(previous):
            return MergeResult("error", reason="rollback needs two commit ids")
        parents = self._git(
            self.repo, "rev-list", "--parents", "-n1", merge_sha)
        parts = parents.stdout.split()
        if parents.returncode != 0 or len(parts) < 3:
            return MergeResult(
                "error", merge_sha=merge_sha, previous=previous,
                reason="that is not a merge commit made here",
            )
        resolved = self._git(self.repo, "rev-parse", "--verify", f"{previous}^{{commit}}")
        if resolved.returncode != 0 or resolved.stdout.strip() != parts[1]:
            return MergeResult(
                "error", merge_sha=merge_sha, previous=previous,
                reason="the previous head is not the first parent of that merge",
            )
        previous = resolved.stdout.strip()
        target_ref = f"refs/heads/{self.target}"
        checked = self._checked_out()
        if checked:
            dirty = self._dirty(checked)
            if dirty:
                return MergeResult(
                    "human", merge_sha=merge_sha, previous=previous,
                    reason=(f"{self.target} is checked out at {checked} with local "
                            f"changes ({dirty}); roll it back there by hand"),
                )
        back = self._git(
            self.repo, "update-ref", target_ref, previous, merge_sha)
        if back.returncode != 0:
            return MergeResult("moved", merge_sha=merge_sha, previous=previous,
                               reason=f"{self.target} no longer points at {merge_sha[:10]}")
        if checked:
            synced = self._git(Path(checked), "reset", "--hard", previous)
            if synced.returncode != 0:
                return MergeResult(
                    "error", merge_sha=merge_sha, previous=previous,
                    reason=(f"{self.target} moved back but {checked} could not follow: "
                            + (synced.stderr or synced.stdout).strip()[:200]),
                )
        return MergeResult("merged", merge_sha=merge_sha, previous=previous,
                           reason="rolled back")


async def run_merge(gate: MergeGate, sha: str, *,
                    store: RunStore | None = None,
                    parent_run_id: str = "") -> MergeResult:
    """Run the gate off the event loop and journal the attempt as a Run."""
    rid = f"merge-{time.time_ns()}"
    run = Run(run_id=rid, role="merge", parent_run_id=parent_run_id,
              workspace=f"merge:{gate.target}")
    if store is not None:
        store.start(run)
    result = await asyncio.to_thread(gate.attempt, sha)
    if store is not None:
        store.finish(rid, "done" if result.merged else "failed",
                     {**result.to_dict(), "summary": result.summary()})
    return result


async def run_rollback(gate: MergeGate, merge_sha: str, previous: str, *,
                       store: RunStore | None = None,
                       parent_run_id: str = "") -> MergeResult:
    rid = f"rollback-{time.time_ns()}"
    run = Run(run_id=rid, role="merge", parent_run_id=parent_run_id,
              workspace=f"merge:{gate.target}")
    if store is not None:
        store.start(run)
    result = await asyncio.to_thread(gate.rollback, merge_sha, previous)
    if store is not None:
        store.finish(rid, "done" if result.merged else "failed",
                     {**result.to_dict(),
                      "summary": "Rolled the branch back." if result.merged
                      else result.summary()})
    return result
