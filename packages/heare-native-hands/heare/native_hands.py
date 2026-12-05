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
from pathlib import Path

import httpx

from heare import layout, logs, part
from heare.config import Settings
from heare.core.i18n import N_

logger = logging.getLogger("heare.native_hands")

CHANNEL = "native-hands"
ABOUT = "runs direct machine skills on this host: read_file, list_dir, grep, and run (/bin/sh)."

RUN_S = 300.0
RUN_MAX_S = 600.0
OUTPUT_CHARS = 8000
READ_BYTES = OUTPUT_CHARS * 4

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
    "within": 30.0,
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

_NATIVE_SKILLS = [_RUN_SKILL, _READ_FILE_SKILL, _LIST_DIR_SKILL, _GREP_SKILL]
_SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".mypy_cache", ".ruff_cache"}


def _int_arg(raw: object, default: int, lo: int, hi: int) -> int:
    try:
        val = int(raw)  # type: ignore[arg-type] — untrusted model argument
    except (TypeError, ValueError):
        return default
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


async def run_direct_skill(args: dict, name: str = "run") -> tuple[bool, str]:
    """Execute a direct native-hands skill call without a secondary LLM loop."""
    if name == "read_file":
        return await asyncio.to_thread(_read_file_skill, args)
    if name == "list_dir":
        return await asyncio.to_thread(_list_dir_skill, args)
    if name == "grep":
        return await asyncio.to_thread(_grep_skill, args)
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

        async def _handle_skill(event: dict) -> None:
            if not wire_ref:
                return
            wire = wire_ref[0]
            sname = str(event.get("name") or "")
            wire.report({"work": f"{sname}"})
            try:
                ok, result = await run_direct_skill(event.get("args") or {}, sname)
            except Exception as exc:
                ok, result = False, f"Failed: {exc}"
            finally:
                wire.report({"work": N_("waiting")})
            await wire.post(f"/api/skills/{event['id']}", {"ok": ok, "result": result})

        def on_event(event: dict) -> None:
            if event.get("kind") == "call":
                asyncio.create_task(_handle_skill(event))

        async def work(wire: part.Wire) -> None:
            wire_ref[:] = [wire]
            wire.report({"work": N_("waiting")})
            await asyncio.Future()

        return await part.live(
            {"channel": CHANNEL, "forms": [], "about": ABOUT,
             "key": f"{CHANNEL}@{host}", "host": host,
             "package": "heare-native-hands",
             "skills": _NATIVE_SKILLS,
             "ui": [{"name": "work", "kind": "label", "label": N_("Work"),
                     "value": N_("waiting"), "head": True}]},
            work, hello="native hands", settings=settings, client=client,
            on_event=on_event)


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
