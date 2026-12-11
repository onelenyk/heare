"""A log line says when; a warning that repeats is written once and counted."""

from __future__ import annotations

import logging

from heare.logs import MAX_MESSAGE, Book, Once


def _record(msg, *args, level=logging.WARNING, name="heare.x"):
    return logging.LogRecord(name, level, __file__, 1, msg, args, None)


def test_a_repeated_warning_is_held_back_and_then_counted():
    now = [0.0]
    once = Once(quiet_s=300, clock=lambda: now[0])

    assert once.filter(_record("the brain did not take %s", "/a"))
    assert not once.filter(_record("the brain did not take %s", "/b"))
    assert not once.filter(_record("the brain did not take %s", "/c"))

    now[0] = 301
    again = _record("the brain did not take %s", "/d")
    assert once.filter(again)
    assert again.getMessage() == "the brain did not take /d (ще 2 раз за 5 хв)"


def test_other_warnings_and_plain_info_are_not_held():
    once = Once(clock=lambda: 0.0)
    assert once.filter(_record("one"))
    assert once.filter(_record("two"))
    assert once.filter(_record("one", name="heare.y"))
    assert once.filter(_record("said", level=logging.INFO))
    assert once.filter(_record("said", level=logging.INFO))


def test_usr1_writes_where_every_thread_stands():
    import subprocess
    import sys

    code = ("from heare import logs; import os, signal, time; logs.setup(); "
            "os.kill(os.getpid(), signal.SIGUSR1); time.sleep(0.2)")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0
    assert "Current thread" in done.stderr or "Thread 0x" in done.stderr


def test_the_book_keeps_the_newest_lines_and_no_more():
    book = Book(limit=3, clock=lambda: 10.0)
    for n in range(5):
        book.add("stream", "eyes@mac", "info", f"line {n}")

    assert len(book) == 3
    assert [line.message for line in book.recent()] == ["line 4", "line 3", "line 2"]
    assert [line.message for line in book.recent(limit=2)] == ["line 4", "line 3"]


def test_a_log_line_is_one_bounded_line_and_its_level_is_known():
    book = Book(clock=lambda: 42.0)
    added = book.add("  stream\t broke\nagain  ", " eyes@mac ", "SHOUTING",
                     "x" * (MAX_MESSAGE + 50))

    assert added.kind == "stream broke again"
    assert added.part == "eyes@mac"
    assert added.level == "info"
    assert len(added.message) == MAX_MESSAGE
    assert "\n" not in added.message and "\t" not in added.message
    assert added.at == 42.0
    assert book.recent(part="eyes@mac") == [added]
    assert book.recent(part="voice@mac") == []


def test_a_log_line_needs_a_message_and_can_be_cleared():
    import pytest

    book = Book()
    with pytest.raises(ValueError):
        book.add("stream", "eyes@mac", "warning", "   \n ")
    book.add("stream", "eyes@mac", "warning", "the camera is gone")
    assert len(book) == 1
    book.clear()
    assert len(book) == 0
