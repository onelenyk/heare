"""How omp is found, and how it is set up.

The assistant does not drive a model itself; it starts omp's own process
(``omp --mode rpc``) and speaks to it over stdio. One agent, one table
entry — there is no second runner to stay general for, so the table holds
one row and the helpers speak its name plainly.

A daemon started by launchd inherits a minimal ``PATH``. A bare ``omp`` is
therefore found only when the person happens to have it in one of the
places launchd sees — so ``resolve`` looks in the usual install directories
too, and the hands spawn an absolute path.

Nothing here returns a secret. Sign-in for omp is its own store under the
agent's home; a key is reported as present or absent, never as a value.
``env`` starts from an allowlist — a path home, a locale and the agent's
own configuration folders — and adds exactly one key, the one the person
chose. The hands' own tokens and every other exported secret stay behind.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import BinaryIO, TypedDict

from heare import keys

# The agent's own home, under the hands': its config, sign-in and sessions
# live here, not in the person's own omp. omp reads ``$HOME/.omp``.
AGENT_HOME = "omp"

# CLI installers write here and do not always touch the shell's PATH.
_EXTRA_DIRS = (
    "~/.superset/bin",
    "~/.local/bin",
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "/usr/bin",
    "~/.npm-global/bin",
    "~/.bun/bin",
    "~/.volta/bin",
)

# What a spawned agent may inherit: where commands are, its home, the
# locale, and its own configuration folders. Nothing that carries a
# credential. ``HOME`` is what lets omp read its own sign-in store.
_ENV_ALWAYS = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TERM")
_ENV_DIRS = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME")

# The person's account gives a coder that must not be lost with the home:
# git's identity and the keys ssh reads.
_CARRIED = (".gitconfig", ".config/git/config")
_CARRIED_KEYS = ".ssh"


class Runner(TypedDict):
    binary: str
    command: list[str]
    label: str


# One agent does the work unless the person names another; two at once made
# three versions of one program in twenty minutes.
KNOWN: dict[str, Runner] = {
    "omp": {
        "binary": "omp",
        "command": ["omp", "--mode", "rpc", "--approval-mode", "write"],
        "label": "omp",
    },
}


class Check(TypedDict):
    name: str
    ok: bool
    detail: str


class Health(TypedDict):
    ok: bool
    checks: list[Check]


class Login(TypedDict):
    ok: bool
    summary: str
    detail: str


def resolve(binary: str) -> str | None:
    """An absolute path to *binary*, or None.

    An absolute path is taken as given. A bare name is looked for on PATH,
    then in the directories ``launchd`` does not put there.
    """
    if not binary:
        return None
    if os.path.isabs(binary):
        return binary if os.path.exists(binary) else None
    found = shutil.which(binary)
    if found:
        return found
    for directory in _EXTRA_DIRS:
        path = Path(os.path.expanduser(directory)) / binary
        if path.exists() and os.access(path, os.X_OK):
            return str(path)
    return None


def detect() -> list[dict[str, str]]:
    """Every known runner this machine has: type, binary and its path."""
    found: list[dict[str, str]] = []
    for kind, runner in KNOWN.items():
        path = resolve(runner["binary"])
        if path:
            found.append({"type": kind, "binary": runner["binary"], "path": path})
    return found


def agent_home(root: Path | None = None) -> Path:
    """Where the agent keeps its own omp: not the person's."""
    return (root or Path.home() / ".heare" / "machine") / AGENT_HOME


def agent_env(home: Path, base: dict[str, str] | None = None) -> dict[str, str]:
    """*base* pointed inside *home*: omp reads and writes its config,
    sign-in and sessions there, and nothing of the person's own omp.

    Two things are carried over into the new home, because a coder without
    them cannot do the work: git's identity (an ``include``) and the ssh
    keys (a link — the agent could already read them; this only lets ssh
    find them).
    """
    inner = home / "home"
    for path in (inner, home / "config", home / "data", home / "state",
                 home / "cache"):
        path.mkdir(parents=True, exist_ok=True)
    person = Path(os.environ.get("HOME") or Path.home())
    _carry_identity(inner, person)
    _carry_keys(inner, person)
    env = dict(base or {})
    env.update({
        "HOME": str(inner),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_STATE_HOME": str(home / "state"),
        "XDG_CACHE_HOME": str(home / "cache"),
    })
    return env


def _carry_identity(home: Path, person: Path) -> None:
    """git's own config, included: the person's name, email and signing."""
    lines = ["# heare: the agent's home; git's identity is the person's"]
    for name in _CARRIED:
        found = person / name
        if found.is_file():
            lines += ["[include]", f"\tpath = {found}"]
    wanted = "\n".join(lines) + "\n"
    path = home / ".gitconfig"
    try:
        if path.read_text(encoding="utf-8") == wanted:
            return
    except OSError:
        pass
    try:
        path.write_text(wanted, encoding="utf-8")
    except OSError:
        pass


def _carry_keys(home: Path, person: Path) -> None:
    """The person's keys, reachable as ``~/.ssh`` from the agent's home."""
    keys_dir = person / _CARRIED_KEYS
    link = home / _CARRIED_KEYS
    if not keys_dir.is_dir() or link.exists():
        return
    try:
        link.symlink_to(keys_dir, target_is_directory=True)
    except OSError:
        pass


def login(binary: str | None = None) -> Login:
    """Whether omp is signed in, without reading a secret."""
    providers = login_providers(binary)
    signed = [p for p in providers if p["authenticated"]]
    if not signed:
        return {
            "ok": False,
            "summary": "No providers signed in",
            "detail": "sign in from the hands' card",
        }
    return {
        "ok": True,
        "summary": f"{len(signed)} provider{'s' if len(signed) != 1 else ''} signed in",
        "detail": ", ".join(str(p["id"]) for p in signed),
    }


def login_providers(binary: str | None = None) -> list[dict]:
    """The providers omp can sign into, each with whether it already is.

    Asked of omp itself (``get_login_providers``), so the list is the same
    omp will work with — not a guess from the folders on disk.
    """
    target = resolve(binary or KNOWN["omp"]["binary"])
    if target is None:
        return []
    proc_env = agent_env(agent_home(), env("login", ""))
    try:
        proc = subprocess.Popen(
            [target, "--mode", "rpc", "--no-session"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=proc_env, start_new_session=True, text=True,
        )
    except OSError:
        return []
    try:
        ready = proc.stdout.readline() if proc.stdout else ""
        if not ready.strip():
            return []
        with contextlib.suppress(OSError, BrokenPipeError):
            proc.stdin.write(json.dumps({"id": "g", "type": "get_login_providers"})
                             + "\n")
            proc.stdin.flush()
        for line in proc.stdout:
            try:
                frame = json.loads(line)
            except ValueError:
                continue
            if frame.get("type") == "response" and frame.get("id") == "g":
                data = frame.get("data") or {}
                providers = data.get("providers") or []
                return [
                    {"id": p.get("id"), "name": p.get("name"),
                     "authenticated": bool(p.get("authenticated"))}
                    for p in providers if isinstance(p, dict)
                ]
        return []
    finally:
        with contextlib.suppress(OSError, BrokenPipeError):
            proc.stdin.close()
        with contextlib.suppress(subprocess.SubprocessError):
            proc.wait(timeout=5)


def env(
    auth: str,
    auth_env: str,
    model: str = "",
) -> dict[str, str]:
    """The environment for a spawned omp: an allowlist, plus one key.

    The hands' environment holds the person's whole shell; an agent has no
    business seeing it. Only the path, home, locale and the agent's own
    configuration folders cross over, and exactly one credential: the
    variable the person chose. A login run carries none — omp uses its own
    sign-in store.
    """
    merged: dict[str, str] = {}
    for name in _ENV_ALWAYS:
        value = os.environ.get(name)
        if value:
            merged[name] = value
    merged.setdefault("HOME", str(Path.home()))
    merged.setdefault("PATH", os.defpath)
    for name in _ENV_DIRS:
        value = os.environ.get(name)
        if value:
            merged[name] = value

    if auth == "key" and auth_env:
        value = keys.get(auth_env)
        if value is not None:
            merged[auth_env] = value
    return merged


def health(
    binary: str | None,
    auth: str,
    auth_env: str,
    model: str = "",
) -> Health:
    """The things omp needs: a binary, a way in, and a process that speaks.

    The last one is the smoke test the hands were missing: «Check» starts
    omp and asks it whether it is up.
    """
    target = binary or KNOWN["omp"]["binary"]
    resolved = resolve(target)
    checks: list[Check] = [{
        "name": "binary",
        "ok": resolved is not None,
        "detail": resolved or f"{target} was not found",
    }]

    if auth == "login":
        state = login()
        detail = state["summary"]
        if state["detail"]:
            detail = f"{detail} — {state['detail']}"
        checks.append({"name": "auth", "ok": state["ok"], "detail": detail})
    elif auth == "key":
        present = bool(auth_env) and keys.get(auth_env) is not None
        source = keys.source(auth_env) if auth_env else None
        where = f" ({source})" if present and source else ""
        checks.append({
            "name": "auth",
            "ok": present,
            "detail": f"{auth_env or 'no variable'} is "
                      f"{'set' if present else 'not set'}{where}",
        })
    else:
        checks.append({
            "name": "auth",
            "ok": False,
            "detail": f"unknown sign-in mode: {auth}",
        })

    if resolved is not None:
        checks.append(_agent_check(
            resolved, agent_env(agent_home(), env(auth, auth_env, model))))

    return {"ok": all(check["ok"] for check in checks), "checks": checks}


def _agent_check(binary: str, env: dict[str, str]) -> Check:
    """Start omp and ask it whether it is up: the smoke test."""
    try:
        err: BinaryIO | int = tempfile.TemporaryFile()
    except OSError:
        err = subprocess.DEVNULL
    try:
        proc = subprocess.Popen(
            [binary, "--mode", "rpc", "--no-session"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
            env=env, start_new_session=True, text=True,
        )
    except OSError as exc:
        return {"name": "agent", "ok": False, "detail": f"could not start: {exc}"}
    try:
        ready = proc.stdout.readline() if proc.stdout else ""
        if not ready.strip():
            return {"name": "agent", "ok": False,
                    "detail": f"exited with {proc.wait(timeout=5)}{_said(err)}"}
        try:
            frame = json.loads(ready)
        except ValueError:
            frame = {}
        if frame.get("type") == "ready":
            return {"name": "agent", "ok": True, "detail": "omp answers"}
        return {"name": "agent", "ok": False, "detail": f"not ready: {ready[:80]}"}
    finally:
        if proc.stdin:
            with contextlib.suppress(OSError, BrokenPipeError):
                proc.stdin.close()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        if err is not subprocess.DEVNULL and isinstance(err, tempfile._TemporaryFileWrapper):
            err.close()


def _said(err: BinaryIO | int) -> str:
    """The last words a failed start left behind, if any."""
    if isinstance(err, int):
        return ""
    try:
        err.seek(0)
        text = err.read().decode("utf-8", "replace").strip()
    except (OSError, ValueError):
        return ""
    if not text:
        return ""
    return ": " + " ".join(text.splitlines()[-2:])[:200]
