"""How every process of heare writes its log: a time on each line, and a
warning that repeats written once, with how often it came.

Seven entry points each called ``basicConfig`` their own way, with no time
on a line: a log read the morning after could not say when the voice fell.
"""

from __future__ import annotations

import faulthandler
import logging
import signal
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from heare.core.i18n import _

FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
DATE = "%Y-%m-%d %H:%M:%S"
# The same warning again inside this is counted, not written.
QUIET_S = 300.0
# What the brain keeps of what the parts reported about themselves: recent
# enough to see a process going wrong, never a history of its own.
LIMIT = 200
MAX_MESSAGE = 500
MAX_FIELD = 64
LEVELS = ("debug", "info", "warning", "error")


class Once(logging.Filter):
    """Lets a repeated record through once per ``quiet_s``; the next one
    that passes says how many were held back. A repeat is the same logger,
    level and message template, whatever its arguments."""

    def __init__(self, quiet_s: float = QUIET_S, clock=time.monotonic) -> None:
        super().__init__()
        self.quiet_s = quiet_s
        self._clock = clock
        self._seen: dict[tuple[str, int, str], tuple[float, int]] = {}

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno < logging.WARNING or record.exc_info:
            return True
        key = (record.name, record.levelno, str(record.msg))
        now = self._clock()
        last = self._seen.get(key)
        if last is not None and now - last[0] < self.quiet_s:
            self._seen[key] = (last[0], last[1] + 1)
            return False
        held = last[1] if last else 0
        self._seen[key] = (now, 0)
        if held:
            record.msg = f"{record.msg} " + _("({n} more times in {m} min)").format(n=held, m=int(self.quiet_s // 60))
        return True


def _word(value: object, fallback: str) -> str:
    text = " ".join(str(value or "").split())[:MAX_FIELD]
    return text or fallback


@dataclass(frozen=True)
class Entry:
    """One process event a part reported: what happened, never what was said.

    ``kind`` is the part's own short name for the event (``stream``,
    ``skill``, ``trouble``); ``part`` is the authenticated part it came
    from; ``level`` is one of ``LEVELS``. ``message`` is one bounded line
    of diagnostics, not conversation.
    """

    kind: str
    part: str
    level: str
    message: str
    at: float

    def view(self) -> dict[str, object]:
        return {"kind": self.kind, "part": self.part, "level": self.level,
                "message": self.message, "at": self.at}


class Book:
    """The newest process events, bounded: a part that loops cannot grow it.

    A part reports over the door; the feature reads from here. Nothing
    from the conversation reaches this book, and nothing written here
    reaches the model.
    """

    def __init__(self, limit: int = LIMIT, clock=time.time) -> None:
        self._lines: deque[Entry] = deque(maxlen=max(1, limit))
        self._clock = clock
        self._lock = threading.Lock()

    def add(self, kind: object, part: object, level: object,
            message: object, at: object = None) -> Entry:
        """Take one line, cleaned to one bounded line; a level it does not
        know is ``info``, and a missing message is refused."""
        text = " ".join(str(message or "").split())
        if not text:
            raise ValueError("a log line needs a message")
        said = str(level or "").strip().lower()
        when = (float(at) if isinstance(at, (int, float))
                and not isinstance(at, bool) else self._clock())
        entry = Entry(kind=_word(kind, "event"), part=_word(part, ""),
                      level=said if said in LEVELS else "info",
                      message=text[:MAX_MESSAGE], at=when)
        with self._lock:
            self._lines.append(entry)
        return entry

    def recent(self, limit: int | None = None,
               part: str | None = None) -> list[Entry]:
        """The newest first; *part* narrows it to one part."""
        with self._lock:
            lines = list(self._lines)
        if part is not None:
            lines = [line for line in lines if line.part == part]
        if limit is not None:
            lines = lines[-max(0, limit):] if limit > 0 else []
        return list(reversed(lines))

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._lines)


# The brain's one book: the door writes, the logs feature reads.
RECENT = Book()


def setup(verbose: bool = False) -> None:
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING,
                        format=FORMAT, datefmt=DATE)
    for handler in logging.getLogger().handlers:
        handler.addFilter(Once())
    # `kill -USR1 <pid>` writes where every thread of a stuck process is,
    # into its log. 25 October: the voice hung after a brain restart and
    # nothing could say where.
    if hasattr(signal, "SIGUSR1"):
        faulthandler.register(signal.SIGUSR1, all_threads=True)


def say(text: str) -> None:
    """A line for the person reading the log, not a warning: what the
    process is doing, with when."""
    print(f"{time.strftime(DATE)} {text}", file=sys.stderr, flush=True)
