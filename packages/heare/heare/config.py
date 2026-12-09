"""Settings, read from ``~/.heare/config.toml``.

Live: the file is looked at again whenever it changes, so a provider or a
model chosen while the assistant runs takes effect on the next reply. A
dead lever is worse than no lever.

Every distribution that needs a setting makes its own Settings and asks it
for plain values; the file is the one place they agree on. The port is the
exception to "live": a socket is bound once, so a new port needs a restart.
"""

from __future__ import annotations

import json
import re
import socket
import tomllib
from pathlib import Path

from heare import keys
from heare.core import i18n

HOME = Path.home() / ".heare"
# The owner's: what a backup carries and a restore puts back.
MEMORY = HOME / "memory"
SETTINGS = HOME / "settings"
# This machine's bonds — tokens, the parts it runs, sockets. Never in a
# backup: a restored memory on a new Mac pairs its own parts.
MACHINE = HOME / "machine"
BACKUPS = HOME / "backups"
OLD = HOME / "old"


# What a setting is when the file does not say. Only what a part cannot
# sensibly default by itself belongs here.
DEFAULTS = {
    "identity_file": SETTINGS / "identity.json",
    "db_path": MEMORY / "heare.db",
    "memory_dir": MEMORY / "profile",
    "events_dir": MEMORY / "journal",
    "screens_dir": MEMORY / "screens",
    # What the ear heard, kept beside what it was taken for.
    "heard_dir": MEMORY / "heard",
    "intents_path": MEMORY / "reminders.json",
    "backups_dir": BACKUPS,
    "parts_file": MACHINE / "parts.json",
    "part_tokens_file": MACHINE / "part_tokens.json",
    "pair_codes_file": MACHINE / "pair_codes.json",
    "parts_dir": MACHINE / "parts",
    "api_token_file": MACHINE / "api_token",
    "machine_token_file": MACHINE / "machine_token",
    "machine_name_file": MACHINE / "machine_name",
    # Where the brain is. Empty means this machine — a body on another one
    # is told once, by the setup form.
    "url": "",
    "api_port": 9790,
    # This machine only. A container sets 0.0.0.0 so its published port
    # reaches it; the master token still guards every route but the page.
    "api_host": "127.0.0.1",
    # Where the keeper's setup form listens. Fixed, with a fallback to the
    # next free port; the address is printed when the form starts.
    "setup_port": 9791,
    # The agent that does the work; one at a time.
    "executor": "omp",
    # Which binary and how it signs in. A blank binary means "find the
    # known one"; a key is named by its variable, never kept here.
    "executor_binary": "",
    "executor_model": "",
    "executor_auth": "login",
    "executor_auth_env": "",
    # How much the agent does without asking: careful · normal · auto.
    "executor_mode": "normal",
    # Which coding path the brain offers: native direct tools, omp's code
    # skill, or both. A preference hides the other only when the chosen one
    # is present, so a machine with one executor still has a way to code.
    "work_executor": "native",
    # Who weighs an action in «normal»; blank: the one that writes tasks.
    "judge_provider": "",
    # Where agents work. Never the home folder: on 12 October an agent
    # left files in four places there.
    "executor_cwd": Path.home() / "heare-work",
    # The project's own check, run after a successful coding task; empty
    # means the run has no machine-checked evidence and verified stays false.
    "verify_command": "",
    "context_tokens": 6000,
    # Proactivity has brakes: no unsolicited news at night, and only this
    # many news intents a day. Reminders the person asked for are exempt.
    "quiet_from": "22:00",
    "quiet_to": "08:00",
    "unsolicited_per_day": 1,
    # A daily pass over yesterday's conversation, in local time. It only
    # proposes facts; the owner still confirms them.
    "review_enabled": True,
    "review_hour": 4,
    # The playback switches a body does not remember by itself. The
    # microphone has no entry on purpose: it always boots paused, and
    # turning it on is the person's act in LIVE, never a restored file.
    "voice_speaker": True,
    "voice_volume": 1.0,
    "eyes_looking": True,
    "hands_taking": True,
    # Whether the brain asks once a day for a newer heare, and where.
    "update_check": True,
    "update_feed": "https://api.github.com/repos/onelenyk/heare/releases/latest",
    # Where an entry code is also sent: a chat the person already reads. Empty
    # means nowhere, and the code lives only where it was minted.
    "telegram_chat_id": "",
    "telegram_thread_id": "",
    # Whether a Linux machine takes a published release by itself, instead
    # of waiting for the owner's «Update» on the pult. Off by default: a
    # server that follows the repository is a choice, not a surprise.
    "auto_update": False,
    # What the person hears and sees: uk or en (heare.core.i18n). What a
    # model reads is English whatever this says.
    "language": "en",
}


def _hour_of_day(value: str | int | float | bool) -> int:
    """An hour of the day, 0–23, refused where it is written, not where used."""
    if isinstance(value, bool):
        raise ValueError("review_hour is an hour of the day, 0–23")
    if isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            raise ValueError("review_hour is an hour of the day, 0–23")
        hour = int(text)
    elif isinstance(value, int):
        hour = value
    else:
        raise ValueError("review_hour is an hour of the day, 0–23")
    if not 0 <= hour <= 23:
        raise ValueError("review_hour is an hour of the day, 0–23")
    return hour


class Settings:
    def __init__(self, path: Path | None = None, **overrides) -> None:
        self._path = path or SETTINGS / "config.toml"
        self._overrides = overrides
        self._seen: float | None = None
        self._data: dict = {}

    def _read(self) -> dict:
        try:
            changed = self._path.stat().st_mtime
        except OSError:
            return {}
        if changed != self._seen:
            try:
                self._data = tomllib.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError):
                self._data = {}
            self._seen = changed
        return self._data

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        if name in self._overrides:
            return self._overrides[name]
        if name.endswith("_api_key"):
            return keys.get(name.upper())
        return self._read().get(name, DEFAULTS.get(name, ""))

    @property
    def base(self) -> str:
        """Where the brain is: its own machine unless the file names another."""
        url = str(self.url).rstrip("/")
        return url or f"http://127.0.0.1:{self.api_port}"

    @property
    def path(self) -> Path:
        """The file these settings are read from and written to."""
        return self._path

    def forget_pairing(self) -> None:
        """A machine that is its own brain keeps no pairing with another one.

        The token would otherwise outlive the role: every local part would
        knock with a key this brain never issued and be refused forever.
        """
        Path(self.machine_token_file).unlink(missing_ok=True)
        Path(self.machine_name_file).unlink(missing_ok=True)
        self.set("url", "")

    @property
    def host(self) -> str:
        """What this machine's parts are called after: the name it was paired
        under. Never the network's name of the day — on 5 November a reboot
        turned MBP-M4--Nazar.lan into MacBook-Pro-M4--Nazar.local, and the
        brain refused every part as «not your name»."""
        return machine_host(Path(self.machine_name_file))

    @property
    def secret(self) -> str:
        """What a part knocks with: a machine's own pairing first, the master
        second. A machine that paired for a brain elsewhere has no master."""
        machine = Path(self.machine_token_file)
        if machine.is_file():
            return machine.read_text(encoding="utf-8").strip()
        return Path(self.api_token_file).read_text(encoding="utf-8").strip()

    def view(self) -> dict:
        """The plain settings as the file has them — never a key."""
        return {
            k: v for k, v in self._read().items()
            if isinstance(v, (str, int, float, bool)) and "key" not in k.lower()
        }

    def set(self, name: str, value: str | int | float | bool) -> None:
        """Change one plain setting in the file. Heard on the next turn."""
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name) or "key" in name:
            raise ValueError(f"not a setting: {name!r}")
        if not isinstance(value, (str, int, float, bool)):
            raise ValueError("a setting is text, a number or a switch")
        if name == "review_hour":
            value = _hour_of_day(value)
        rendered = (
            ("true" if value else "false") if isinstance(value, bool)
            else json.dumps(value, ensure_ascii=False)
        )
        line = f"{name} = {rendered}"
        try:
            lines = self._path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        # Top-level keys end where the first table begins.
        top = next((i for i, text in enumerate(lines) if text.lstrip().startswith("[")),
                   len(lines))
        for i in range(top):
            if re.match(rf"\s*{name}\s*=", lines[i]):
                lines[i] = line
                break
        else:
            lines.insert(top, line)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self._seen = None


# Every process says things to the person in the chosen language — a CLI, the
# keeper's form — unless its owner tells i18n where else to look.
_chosen = Settings()
i18n.choose(lambda: str(_chosen.language))


def machine_host(name_file: Path = MACHINE / "machine_name") -> str:
    """The paired name if there is one, else the host's (a brain's own
    machine is never paired). Settings.host says why."""
    try:
        name = name_file.read_text(encoding="utf-8").strip()
    except OSError:
        name = ""
    return name or socket.gethostname()

