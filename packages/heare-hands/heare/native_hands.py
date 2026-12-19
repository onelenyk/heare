"""The native hands: direct machine skills (read_file, list_dir, grep, run) with no agent.

    uv run python -m heare.native_hands

These hands are a pure skill-providing part: they knock with their skills,
listen for ``call`` events, and execute them directly without a secondary LLM.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import signal
import sys
import tempfile
import time
from pathlib import Path

import httpx

from heare import layout, logs, part
from heare.reach import changes
from heare.reach.git import git_changes, revert_changes
from heare.config import Settings
from heare.core.forms import restricted
from heare.core.i18n import N_

logger = logging.getLogger("heare.native_hands")

CHANNEL = "native-hands"
ABOUT = ("runs direct machine skills on this host: read_file, write_file, edit_file, "
         "apply_patch, glob, list_dir, grep, git_diff, execute_code, and run (/bin/sh).")

RUN_S = 300.0
RUN_MAX_S = 600.0
OUTPUT_CHARS = 8000
READ_BYTES = OUTPUT_CHARS * 4
WRITE_BYTES = 2_000_000
GIT_S = 60.0
EXECUTE_CODE_S = 55.0

# What a command's shell is given: a terminal's world, without the keys a
# service may carry in its own environment.
KEEP_ENV = ("HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "TERM",
            "SSH_AUTH_SOCK")
SHELL_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin",
              "/usr/sbin", "/sbin")

# Never, whatever the mode: sudo hangs without a TTY, and the rest take the
# machine over or hand out what is not the work's.
NEVER = ("sudo", "sudoedit", "doas", "security", "launchctl", "csrutil")
NEVER_SAID = ("spctl --master-disable", "diskutil erase", ".heare/machine",
              ".heare/memory", "Library/Keychains", ".ssh", ".aws", ".gnupg",
              ".netrc", "id_rsa", "id_ed25519")
ERASE_ROOT = re.compile(r"(?:^|[;&|]\s*)rm\s+(?:-[^\s]+\s+)*/(?:\s|$|\*)")

_RUN_SKILL = {
    "name": "run",
    "about": "Run one shell command on this machine with /bin/sh (ls, ps, git, brew, open, etc.).",
    "effect": "change",
    "tier": "exec",
    "approval": "brain",
    "within": 120.0,
    "params": {
        "type": "object",
        "required": ["command"],
        "properties": {
            "command": {"type": "string", "description": "The shell command line."},
            "cwd": {"type": "string", "description": "Optional working directory; ~ is home."},
            "timeout": {"type": "integer",
                        "description": "Optional timeout in seconds (1..600, default 300)."},
        },
    },
}

_READ_FILE_SKILL = {
    "name": "read_file",
    "about": "Read lines from a text file on this machine without running a shell command.",
    "effect": "read",
    "tier": "read",
    "approval": "brain",
    "params": {
        "type": "object",
        "required": ["path"],
        "properties": {
            "path": {"type": "string", "description": "Path to the file (~ is home)."},
            "start_line": {"type": "integer", "description": "1-based start line (default 1)."},
            "end_line": {"type": "integer", "description": "Inclusive end line (max 400 lines)."},
        },
    },
}

_LIST_DIR_SKILL = {
    "name": "list_dir",
    "about": "List files and folders inside a directory (~ is home).",
    "effect": "read",
    "tier": "read",
    "approval": "brain",
    "params": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Directory path (~ is home)."},
            "limit": {"type": "integer", "description": "Max entries to return (default 200)."},
        },
    },
}

_GREP_SKILL = {
    "name": "grep",
    "about": "Search for a text or regex pattern inside a file or folder.",
    "effect": "read",
    "tier": "read",
    "approval": "brain",
    "params": {
        "type": "object",
        "required": ["pattern"],
        "properties": {
            "pattern": {"type": "string", "description": "Text or regex pattern to match."},
            "path": {"type": "string", "description": "File or folder to search (~ is home)."},
            "max_matches": {"type": "integer", "description": "Max matching lines (default 50)."},
        },
    },
}

_WRITE_FILE_SKILL = {
    "name": "write_file",
    "about": "Write a text file on this machine atomically, creating parent folders.",
    "effect": "change",
    "tier": "write",
    "approval": "brain",
    "params": {
        "type": "object",
        "required": ["path", "content"],
        "properties": {
            "path": {"type": "string", "description": "Path to write (~ is home)."},
            "content": {"type": "string", "description": "The whole file content (max 2 MB)."},
        },
    },
}

_EDIT_FILE_SKILL = {
    "name": "edit_file",
    "about": "Replace exact old text with new text in a file, keeping the rest untouched.",
    "effect": "change",
    "tier": "write",
    "approval": "brain",
    "params": {
        "type": "object",
        "required": ["path", "old", "new"],
        "properties": {
            "path": {"type": "string", "description": "Path to edit (~ is home)."},
            "old": {"type": "string", "description": "Exact text to find."},
            "new": {"type": "string", "description": "Exact replacement text."},
            "count": {"type": "integer",
                      "description": "Max matches to replace (default 1); more matches is an error."},
        },
    },
}

_APPLY_PATCH_SKILL = {
    "name": "apply_patch",
    "about": "Apply a unified diff with git apply inside a git repository.",
    "effect": "change",
    "tier": "write",
    "approval": "brain",
    "params": {
        "type": "object",
        "required": ["patch"],
        "properties": {
            "patch": {"type": "string", "description": "The unified diff text."},
            "cwd": {"type": "string", "description": "Repository folder (~ is home)."},
        },
    },
}

_GLOB_SKILL = {
    "name": "glob",
    "about": "Find files by glob pattern under a folder, skipping caches and deps.",
    "effect": "read",
    "tier": "read",
    "approval": "brain",
    "params": {
        "type": "object",
        "required": ["pattern"],
        "properties": {
            "pattern": {"type": "string", "description": "Glob pattern, e.g. **/*.py."},
            "path": {"type": "string", "description": "Folder to search (~ is home)."},
            "limit": {"type": "integer", "description": "Max paths to return (default 200)."},
        },
    },
}

_GIT_DIFF_SKILL = {
    "name": "git_diff",
    "about": "Show git status, the diff against HEAD, and untracked file names.",
    "effect": "read",
    "tier": "read",
    "approval": "brain",
    "params": {
        "type": "object",
        "properties": {
            "cwd": {"type": "string", "description": "Repository folder (~ is home)."},
        },
    },
}

_VERIFY_SKILL = {
    "name": "verify",
    "about": "Run the project's own check command and return its exit code and output as evidence.",
    "effect": "change",
    "tier": "exec",
    "approval": "brain",
    "within": 120.0,
    "params": {
        "type": "object",
        "required": ["command"],
        "properties": {
            "command": {"type": "string", "description": "The check command, e.g. make check or pytest -q."},
            "cwd": {"type": "string", "description": "Project folder; ~ is home."},
            "timeout": {"type": "integer", "description": "Optional timeout in seconds (1..600, default 300)."},
        },
    },
}

_REVIEW_SKILL = {
    "name": "review",
    "about": "Show the current git diff as a review card, then accept, reject, or rerun it.",
    "effect": "change",
    "tier": "write",
    "approval": "brain",
    "params": {
        "type": "object",
        "required": ["action"],
        "properties": {
            "action": {"type": "string", "enum": ["open", "accept", "reject", "rerun"]},
            "run": {"type": "string", "description": "The review id from the card."},
            "cwd": {"type": "string", "description": "Repository folder (~ is home)."},
            "task": {"type": "string", "description": "The task to rerun."},
        },
    },
}

_EXECUTE_CODE_SKILL = {
    "name": "execute_code",
    "about": ("Run a short Python script in a working directory and return stdout/stderr. "
              "Prefer this over many sequential read_file/grep calls."),
    "effect": "change",
    "tier": "exec",
    "approval": "brain",
    "within": 60.0,
    "params": {
        "type": "object",
        "required": ["code"],
        "properties": {
            "code": {"type": "string", "description": "Python code to execute"},
            "cwd": {"type": "string",
                    "description": "Working directory (defaults to current directory)"},
        },
    },
}

_NATIVE_SKILLS = [_RUN_SKILL, _VERIFY_SKILL, _READ_FILE_SKILL, _WRITE_FILE_SKILL,
                  _EDIT_FILE_SKILL, _APPLY_PATCH_SKILL, _GLOB_SKILL, _LIST_DIR_SKILL,
                  _GREP_SKILL, _GIT_DIFF_SKILL, _REVIEW_SKILL, _EXECUTE_CODE_SKILL]
_SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".mypy_cache", ".ruff_cache"}


def _int_arg(raw: object, default: int, lo: int, hi: int) -> int:
    try:
        val = int(raw)  # type: ignore[arg-type] — untrusted model argument
    except (TypeError, ValueError):
        return min(max(default, lo), hi)
    return min(max(val, lo), hi)


def _folder(raw: object) -> Path | None:
    if not raw:
        return Path.home()
    path = Path(str(raw)).expanduser()
    return path if path.is_dir() else None


def _limit(raw: object) -> float:
    try:
        said = float(raw)  # type: ignore[arg-type] — untrusted model argument
    except (TypeError, ValueError):
        return RUN_S
    return min(max(said, 1.0), RUN_MAX_S)


def _capped(text: str) -> str:
    if len(text) <= OUTPUT_CHARS:
        return text
    return text[:OUTPUT_CHARS] + f"\n… cut, {len(text)} characters in all"


def _atomic_write(path: Path, data: bytes) -> None:
    """Write through a temp file in the same folder, then replace in one step."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def shell_env() -> dict[str, str]:
    """A shell's world, without the keys a service may carry in its own."""
    env = {name: os.environ[name] for name in KEEP_ENV if name in os.environ}
    env.setdefault("HOME", str(Path.home()))
    home = Path.home() / ".local/bin"
    env["PATH"] = ":".join([SHELL_PATH[0], SHELL_PATH[1], str(home), *SHELL_PATH[2:]])
    return env


def refused(command: str) -> str:
    """The first word or phrase that makes a command one the hands never run.

    Matched on the command as written: a shell can go round a list, so this is
    for the honest mistake, not a wall.
    """
    words = set(re.findall(r"[\w.-]+", command))
    for word in NEVER:
        if word in words:
            return word
    for phrase in NEVER_SAID:
        if phrase in command:
            return phrase
    if ERASE_ROOT.search(command):
        return "rm -rf /"
    return ""


async def _finish(process: asyncio.subprocess.Process) -> tuple[bytes, bool]:
    """The command's output, to a cap, and whether it was cut."""
    assert process.stdout is not None
    data = bytearray()
    while True:
        chunk = await process.stdout.read(8192)
        if not chunk:
            await process.wait()
            return bytes(data), False
        data += chunk
        if len(data) >= READ_BYTES:
            await _kill(process)
            return bytes(data), True


async def _kill(process: asyncio.subprocess.Process) -> None:
    """The whole group, not the shell: a command's children are the command."""
    if process.returncode is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            process.kill()
        except ProcessLookupError:
            pass
    try:
        await process.wait()
    except ProcessLookupError:
        pass


async def _shell(command: str, cwd: Path, limit: float) -> str:
    try:
        process = await asyncio.create_subprocess_shell(
            command, cwd=str(cwd), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            start_new_session=True, env=shell_env())
    except OSError as exc:
        return f"Failed: {exc}"
    try:
        said, _cut_out = await asyncio.wait_for(_finish(process), limit)
    except TimeoutError:
        await _kill(process)
        return f"Failed: no end in {int(limit)} s; the command was stopped."
    finally:
        if process.returncode is None:
            await _kill(process)
    text = _capped(said.decode("utf-8", "replace"))
    tail = f"\n{text}" if text else ""
    return f"$ {command}\nexit {process.returncode}{tail}"


async def _verify_skill(args: dict) -> tuple[bool, str]:
    """Run a check command; the exit code is the verdict, the output the evidence."""
    command = str(args.get("command") or "").strip()
    if not command:
        return False, "Failed: no command."
    banned = refused(command)
    if banned:
        return False, f"Not done: {banned} is never run by the hands."
    cwd = _folder(args.get("cwd"))
    if cwd is None:
        return False, f"Failed: no such folder: {str(args.get('cwd'))[:200]}"
    result = await _shell(command, cwd, _limit(args.get("timeout")))
    if result.startswith(("Failed:", "Not done:")):
        return False, result
    match = re.search(r"^exit (-?\d+)$", result, re.MULTILINE)
    code = int(match.group(1)) if match else -1
    output = result.split("\n", 2)[2] if result.count("\n") >= 2 else ""
    tail = _capped(output)[-4000:]
    said = f"verify: {command}\nexit: {code}" + (f"\n{tail}" if tail else "")
    return code == 0, said


def _read_file_skill(args: dict) -> tuple[bool, str]:
    raw_path = str(args.get("path") or "").strip()
    if not raw_path:
        return False, "Failed: no path."
    path = Path(raw_path).expanduser()
    if not path.is_file():
        return False, f"Failed: no such file: {raw_path[:200]}"
    try:
        if path.stat().st_size > 5_000_000:
            return False, "Failed: file is larger than 5 MB."
        raw_bytes = path.read_bytes()
    except OSError as exc:
        return False, f"Failed: {exc}"
    if b"\x00" in raw_bytes[:8192]:
        return False, "Failed: binary file."
    lines = raw_bytes.decode("utf-8", "replace").splitlines()
    start = _int_arg(args.get("start_line"), 1, 1, max(1, len(lines)))
    end = _int_arg(args.get("end_line"), start + 199, start, min(len(lines), start + 399))
    if not lines:
        return True, f"{path}: (empty file)"
    numbered = [f"{idx}: {lines[idx - 1]}" for idx in range(start, end + 1)]
    header = f"{path} (lines {start}-{end} of {len(lines)})"
    return True, _capped(header + "\n" + "\n".join(numbered))


def _list_dir_skill(args: dict) -> tuple[bool, str]:
    folder = _folder(args.get("path"))
    if folder is None:
        return False, f"Failed: no such folder: {str(args.get('path'))[:200]}"
    limit = _int_arg(args.get("limit"), 200, 1, 500)
    try:
        entries = sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError as exc:
        return False, f"Failed: {exc}"
    shown = [f"{p.name}/" if p.is_dir() else p.name for p in entries[:limit]]
    if len(entries) > limit:
        shown.append(f"… and {len(entries) - limit} more")
    if not shown:
        return True, f"{folder}: (empty directory)"
    return True, _capped(f"{folder}\n" + "\n".join(shown))


def _grep_skill(args: dict) -> tuple[bool, str]:
    pattern = str(args.get("pattern") or "")
    if not pattern:
        return False, "Failed: no pattern."
    raw_path = str(args.get("path") or "~").strip() or "~"
    target = Path(raw_path).expanduser()
    if not target.exists():
        return False, f"Failed: no such path: {raw_path[:200]}"
    max_matches = _int_arg(args.get("max_matches"), 50, 1, 200)
    try:
        regex = re.compile(pattern)
    except re.error:
        regex = re.compile(re.escape(pattern))

    matches: list[str] = []

    def _scan(file_path: Path, rel: str) -> None:
        try:
            if file_path.stat().st_size > 1_000_000:
                return
            head = file_path.read_bytes()
        except OSError:
            return
        if b"\x00" in head[:1024]:
            return
        for lineno, line in enumerate(head.decode("utf-8", "replace").splitlines(), 1):
            if regex.search(line):
                matches.append(f"{rel}:{lineno}: {line[:300]}")
                if len(matches) >= max_matches:
                    return

    if target.is_file():
        _scan(target, target.name)
    else:
        for root, dirs, files in os.walk(target):
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
            for fname in sorted(files):
                fpath = Path(root) / fname
                try:
                    rel = str(fpath.relative_to(target))
                except ValueError:
                    rel = str(fpath)
                _scan(fpath, rel)
                if len(matches) >= max_matches:
                    break
            if len(matches) >= max_matches:
                break

    if not matches:
        return True, "No matches."
    return True, _capped("\n".join(matches))


def _write_file_skill(args: dict) -> tuple[bool, str]:
    raw_path = str(args.get("path") or "").strip()
    if not raw_path:
        return False, "Failed: no path."
    raw = args.get("content")
    content = "" if raw is None else str(raw)
    data = content.encode("utf-8")
    if len(data) > WRITE_BYTES:
        return False, (f"Failed: content is {len(data)} bytes; "
                       f"the limit is {WRITE_BYTES // 1_000_000} MB.")
    path = Path(raw_path).expanduser()
    try:
        _atomic_write(path, data)
    except OSError as exc:
        return False, f"Failed: {exc}"
    lines = len(content.splitlines())
    return True, f"Wrote {len(data)} bytes in {lines} lines to {path}."


def _edit_file_skill(args: dict) -> tuple[bool, str]:
    raw_path = str(args.get("path") or "").strip()
    if not raw_path:
        return False, "Failed: no path."
    old = str(args.get("old") or "")
    new = str(args.get("new") or "")
    if not old:
        return False, "Failed: old text is empty."
    path = Path(raw_path).expanduser()
    if not path.is_file():
        return False, f"Failed: no such file: {raw_path[:200]}"
    count = _int_arg(args.get("count"), 1, 1, 100_000)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return False, f"Failed: {exc}"
    found = text.count(old)
    if found == 0:
        return False, f"Failed: old text not found in {path}."
    if found > count:
        return False, f"Failed: old text found {found} times in {path}; count is {count}."
    data = text.replace(old, new).encode("utf-8")
    try:
        _atomic_write(path, data)
    except OSError as exc:
        return False, f"Failed: {exc}"
    return True, f"Replaced {found} occurrence(s) in {path}."


def _glob_skill(args: dict) -> tuple[bool, str]:
    pattern = str(args.get("pattern") or "").strip()
    if not pattern:
        return False, "Failed: no pattern."
    base = _folder(args.get("path"))
    if base is None:
        return False, f"Failed: no such folder: {str(args.get('path'))[:200]}"
    limit = _int_arg(args.get("limit"), 200, 1, 1000)
    found: list[str] = []
    try:
        for match in base.glob(pattern):
            try:
                rel = match.relative_to(base)
            except ValueError:
                continue
            if any(part in _SKIP_DIRS for part in rel.parts):
                continue
            found.append(f"{rel}/" if match.is_dir() else str(rel))
            if len(found) > limit:
                break
    except (OSError, ValueError, NotImplementedError) as exc:
        return False, f"Failed: {exc}"
    if not found:
        return True, "No matches."
    found.sort()
    shown = found[:limit]
    if len(found) > limit:
        shown.append(f"… and more (limit {limit})")
    return True, _capped("\n".join(shown))


async def _exec(cmd: list[str], cwd: Path, data: bytes | None = None,
                limit: float = GIT_S) -> tuple[int, str]:
    try:
        process = await asyncio.create_subprocess_exec(
            *cmd, cwd=str(cwd),
            stdin=(asyncio.subprocess.PIPE if data is not None
                   else asyncio.subprocess.DEVNULL),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            start_new_session=True, env=shell_env())
    except OSError as exc:
        return 127, f"Failed: {exc}"
    try:
        said, _ = await asyncio.wait_for(process.communicate(data), limit)
    except TimeoutError:
        await _kill(process)
        return -1, f"Failed: no end in {int(limit)} s; the command was stopped."
    return process.returncode or 0, _capped(said.decode("utf-8", "replace"))


async def _in_repo(cwd: Path) -> bool:
    code, out = await _exec(["git", "rev-parse", "--is-inside-work-tree"], cwd)
    return code == 0 and out.strip() == "true"


async def _apply_patch_skill(args: dict) -> tuple[bool, str]:
    patch = str(args.get("patch") or "")
    if not patch.strip():
        return False, "Failed: no patch."
    cwd = _folder(args.get("cwd"))
    if cwd is None:
        return False, f"Failed: no such folder: {str(args.get('cwd'))[:200]}"
    if not await _in_repo(cwd):
        return False, f"Failed: not a git repository: {cwd}"
    code, out = await _exec(["git", "apply", "--whitespace=nowarn", "-"],
                            cwd, patch.encode("utf-8"))
    text = out.strip()
    if code != 0:
        return False, f"Failed: git apply exit {code}: {text or 'no output'}"
    return True, text or "Patch applied."


async def _git_diff_skill(args: dict) -> tuple[bool, str]:
    cwd = _folder(args.get("cwd"))
    if cwd is None:
        return False, f"Failed: no such folder: {str(args.get('cwd'))[:200]}"
    if not await _in_repo(cwd):
        return False, f"Failed: not a git repository: {cwd}"
    code, status = await _exec(["git", "status", "--porcelain"], cwd)
    if code != 0:
        return False, f"Failed: git status exit {code}: {status.strip() or 'no output'}"
    code, diff = await _exec(["git", "diff", "HEAD"], cwd)
    if code != 0:
        # No commits yet: compare the working tree with the index instead.
        code, diff = await _exec(["git", "diff"], cwd)
        if code != 0:
            return False, f"Failed: git diff exit {code}: {diff.strip() or 'no output'}"
    code, untracked = await _exec(["git", "ls-files", "--others", "--exclude-standard"], cwd)
    if code != 0:
        untracked = ""
    lines = ["status:", status.strip() or "(clean)", "", "diff HEAD:",
             diff.strip() or "(none)", "", "untracked:",
             untracked.strip() or "(none)"]
    return True, _capped("\n".join(lines))


_REVIEWS: dict[str, dict] = {}


async def _review_skill(args: dict, wire: object | None = None) -> tuple[bool, str]:
    """Open a review card, or accept/reject the last native diff."""
    action = str(args.get("action") or "").strip().lower()
    if action == "open":
        cwd = _folder(args.get("cwd"))
        if cwd is None:
            return False, f"Failed: no such folder: {str(args.get('cwd'))[:200]}"
        files = await asyncio.to_thread(git_changes, cwd)
        if not files:
            return True, "No changes to review."
        for existing_id, existing in _REVIEWS.items():
            if existing.get("cwd") == str(cwd) and existing.get("files") == files:
                return True, f"Review {existing_id} already open."
        run_id = f"native-{time.time_ns()}"
        task = str(args.get("task") or "").strip()
        _REVIEWS[run_id] = {"files": files, "cwd": str(cwd), "task": task}
        if wire is None:
            return True, f"Review {run_id} ready."
        card = changes.card(
            files,
            review={"part": wire.pid, "run": run_id, "task": task, "native": True},
        )
        answer = await wire.post("/api/skills/show", card)
        if answer.status_code != 200:
            return False, f"Failed: the page did not take the card ({answer.status_code})."
        return True, f"Review {run_id} shown."
    run_id = str(args.get("run") or "").strip()
    if not run_id:
        run_id = next(reversed(_REVIEWS), "")
    found = _REVIEWS.get(run_id)
    if found is None:
        return False, "Failed: no review to act on."
    if action == "accept":
        _REVIEWS.pop(run_id, None)
        return True, f"Accepted review {run_id}."
    if action == "reject":
        cwd = Path(str(found["cwd"]))
        ok, why = await asyncio.to_thread(revert_changes, cwd, found["files"])
        if not ok:
            return False, f"Failed: {why}"
        _REVIEWS.pop(run_id, None)
        return True, f"Rejected review {run_id}: reverted the diff."
    if action == "rerun":
        return True, f"Rerun task: {found.get('task') or '(no task)'}"
    return False, f"Failed: unknown review action: {action or '(none)'}."


async def _execute_code_skill(args: dict) -> tuple[bool, str]:
    """Run a short Python script in a validated working directory."""
    code = str(args.get("code") or "")
    if not code.strip():
        return False, "Failed: no code."
    raw_cwd = str(args.get("cwd") or ".").strip() or "."
    if restricted(raw_cwd) or ERASE_ROOT.search(raw_cwd):
        return False, f"Not done: restricted working directory: {raw_cwd[:200]}"
    cwd = Path(raw_cwd).expanduser()
    if restricted(str(cwd)):
        return False, f"Not done: restricted working directory: {raw_cwd[:200]}"
    if not cwd.is_dir():
        return False, f"Failed: no such folder: {raw_cwd[:200]}"
    try:
        resolved = str(cwd.resolve())
    except OSError:
        resolved = str(cwd)
    if restricted(resolved):
        return False, f"Not done: restricted working directory: {raw_cwd[:200]}"
    rc, out = await _exec([sys.executable, "-c", code], cwd, limit=EXECUTE_CODE_S)
    if out.startswith("Failed:") and rc in (-1, 127):
        return False, out
    tail = f"\n{out}" if out else ""
    return rc == 0, _capped(f"exit {rc}{tail}")


async def run_direct_skill(
    args: dict, name: str = "run", *, wire: object | None = None
) -> tuple[bool, str]:
    """Execute a direct native-hands skill call without a secondary LLM loop."""
    if name == "write_file":
        return await asyncio.to_thread(_write_file_skill, args)
    if name == "edit_file":
        return await asyncio.to_thread(_edit_file_skill, args)
    if name == "apply_patch":
        return await _apply_patch_skill(args)
    if name == "glob":
        return await asyncio.to_thread(_glob_skill, args)
    if name == "git_diff":
        return await _git_diff_skill(args)
    if name == "read_file":
        return await asyncio.to_thread(_read_file_skill, args)
    if name == "list_dir":
        return await asyncio.to_thread(_list_dir_skill, args)
    if name == "grep":
        return await asyncio.to_thread(_grep_skill, args)
    if name == "verify":
        return await _verify_skill(args)
    if name == "review":
        return await _review_skill(args, wire=wire)
    if name == "execute_code":
        return await _execute_code_skill(args)
    if name != "run":
        return False, f"unknown skill: {name}"
    command = str(args.get("command") or "").strip()
    if not command:
        return False, "Failed: no command."
    banned = refused(command)
    if banned:
        return False, f"Not done: {banned} is never run by the hands."
    cwd = _folder(args.get("cwd"))
    if cwd is None:
        return False, f"Failed: no such folder: {str(args.get('cwd'))[:200]}"
    result = await _shell(command, cwd, _limit(args.get("timeout")))
    ok = not result.startswith(("Failed:", "Not done:"))
    return ok, result


async def run(settings: Settings | None = None, host: str | None = None) -> int:
    """The part's life; knocks with its skills and answers ``call`` events."""
    settings = settings or Settings()
    host = host or settings.host
    async with httpx.AsyncClient(timeout=None) as client:
        wire_ref: list[part.Wire] = []
        tasks: dict[int, asyncio.Task] = {}

        def _ident(event: dict) -> int | None:
            value = event.get("id")
            if isinstance(value, int) and not isinstance(value, bool):
                return value
            return None

        async def _handle_skill(event: dict, call_id: int) -> None:
            current = asyncio.current_task()
            try:
                if not wire_ref:
                    return
                wire = wire_ref[0]
                sname = str(event.get("name") or "")
                wire.report({"work": f"{sname}"})
                try:
                    ok, result = await run_direct_skill(
                        event.get("args") or {}, sname, wire=wire)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    ok, result = False, f"Failed: {exc}"
                finally:
                    wire.report({"work": N_("waiting")})
                if current is not None and current.cancelling():
                    return
                await wire.post(f"/api/skills/{call_id}",
                                {"ok": ok, "result": result})
            finally:
                if tasks.get(call_id) is current:
                    tasks.pop(call_id, None)

        def on_event(event: dict) -> None:
            kind = event.get("kind")
            call_id = _ident(event)
            if call_id is None:
                return
            if kind == "call":
                tasks[call_id] = asyncio.create_task(_handle_skill(event, call_id))
            elif kind == "call_cancel":
                task = tasks.pop(call_id, None)
                if task is not None and not task.done():
                    task.cancel()

        async def work(wire: part.Wire) -> None:
            wire_ref[:] = [wire]
            wire.report({"work": N_("waiting")})
            await asyncio.Future()

        try:
            return await part.live(
                {"channel": CHANNEL, "forms": [], "about": ABOUT,
                 "key": f"{CHANNEL}@{host}", "host": host,
                 "package": "heare-native-hands",
                 "skills": _NATIVE_SKILLS,
                 "ui": [{"name": "work", "kind": "label", "label": N_("Work"),
                         "value": N_("waiting"), "head": True}]},
                work, hello="native hands", settings=settings, client=client,
                on_event=on_event)
        finally:
            pending = list(tasks.values())
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)


def main() -> int:
    parser = argparse.ArgumentParser(prog="heare.native_hands")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    logs.setup(args.verbose)
    layout.settle()
    try:
        return asyncio.run(run())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
