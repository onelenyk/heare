"""One boundary for paths: a run reads only inside the folder it was given.

The worker's worktree and the orchestrator's repo share this. Resolving the
real path is what makes a symlink pointing out the same refusal as ``../``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


class OutsideJail(ValueError):
    """A path that resolves outside the folder a run was given."""


def resolve(root: Path, raw: object) -> Path:
    """``raw`` against ``root``, as the machine really sees it."""
    path = Path(str(raw or "").strip()).expanduser()
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def inside(root: Path, path: Path) -> bool:
    return path == root or root in path.parents


def check(root: Path, raw: object) -> Path:
    """Resolve ``raw`` and refuse anything that leaves ``root``."""
    path = resolve(root, raw)
    if not inside(root, path):
        raise OutsideJail(f"{path} is outside {root}")
    return path


# The argument names the coding hands use for a place on disk, and the one
# each hand assumes when the model names none: the hands otherwise fall back
# to the home folder, which is never what a jailed run may read.
PATH_KEYS = ("path", "cwd", "file", "target")
_DEFAULT_KEY = {
    "list_dir": "path",
    "grep": "path",
    "glob": "path",
    "git_diff": "cwd",
    "apply_patch": "cwd",
    "run": "cwd",
    "verify": "cwd",
}


def default_key(skill: str) -> str:
    """The place a hand assumes when the model names none, if it has one."""
    return _DEFAULT_KEY.get(skill, "")


def root_args(root: Path, args: dict[str, Any], skill: str) -> dict[str, Any]:
    """A copy of ``args`` whose paths all resolve inside ``root``.

    Raises ``OutsideJail`` when any of them does not. A hand called without a
    place gets the root instead of the home folder.
    """
    out = dict(args)
    seen = False
    for key in PATH_KEYS:
        if out.get(key):
            out[key] = str(check(root, out[key]))
            seen = True
    key = default_key(skill)
    if not seen and key:
        out[key] = str(root)
    return out
