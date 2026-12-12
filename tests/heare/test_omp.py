"""OmpWorker v2: the live, steerable loop against a fake omp RPC server.

The fake server is a small stdlib-only Python script run as ``omp``; no real
omp binary, no network, no key leaves this process.
"""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import aclosing
from pathlib import Path

import pytest

from heare.reactive.agent.omp import OmpWorker

_FAKE_SERVER = """\
import json, os, sys

marker = os.environ.get("FAKE_MARKER")
records = os.environ.get("FAKE_RECORDS")
abort_marker = os.environ.get("FAKE_ABORT")
no_form = os.environ.get("FAKE_NO_FORM") == "1"

def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

def record_abort():
    if abort_marker:
        with open(abort_marker, "w") as f:
            f.write("abort")

emit({"type": "ready"})

if no_form:
    emit({"type": "prompt_result", "id": "p1", "agentInvoked": True,
          "status": "completed", "sessionSettled": True})
    emit({"type": "session_settled"})
    for line in sys.stdin:
        try:
            frame = json.loads(line)
        except Exception:
            continue
        if frame.get("type") == "abort":
            record_abort()
    sys.exit(0)

emit({"type": "extension_ui_request", "id": "ui_1", "method": "form",
      "html": "<form><input name=choice></form>"})

seen = []
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        frame = json.loads(line)
    except Exception:
        continue
    t = frame.get("type")
    if t in ("steer", "follow_up", "abort"):
        seen.append(t)
        if t == "abort":
            record_abort()
        continue
    if t == "extension_ui_response":
        kind = "cancelled" if frame.get("cancelled") else "data"
        if marker:
            with open(marker, "w") as f:
                f.write(kind)
        emit({"type": "prompt_result", "id": "p1", "agentInvoked": True,
              "status": "completed", "sessionSettled": True})
        emit({"type": "session_settled"})
        break

if records:
    with open(records, "w") as f:
        f.write(json.dumps(seen))
"""


@pytest.fixture
def fake_omp(tmp_path: Path) -> Path:
    script = tmp_path / "fake_omp.py"
    script.write_text(f"#!{sys.executable}\n" + _FAKE_SERVER)
    script.chmod(0o755)
    return script


def _worker(fake: Path, worktree: Path, **kw) -> OmpWorker:
    return OmpWorker(
        "do the task", worktree,
        model="test/model", key_name="TEST_API_KEY", key="fake-key",
        omp=str(fake), **kw,
    )


async def test_form_answer_and_cancel(fake_omp: Path, tmp_path: Path,
                                      monkeypatch) -> None:
    # answer_form -> the fake records "data"
    marker = tmp_path / "answer.txt"
    monkeypatch.setenv("FAKE_MARKER", str(marker))
    worker = _worker(fake_omp, tmp_path)
    await worker.start()
    settled = False
    async with aclosing(worker.events()) as events:
        async for event in events:
            if event["type"] == "form":
                assert event["id"] == "ui_1"
                assert event["html"]
                worker.answer_form("ui_1", {"choice": "x"})
            elif event["type"] == "result":
                assert event["status"] == "completed"
            elif event["type"] == "settled":
                settled = True
    assert settled
    assert marker.read_text() == "data"

    # cancel_form -> the fake records "cancelled"
    marker2 = tmp_path / "cancel.txt"
    monkeypatch.setenv("FAKE_MARKER", str(marker2))
    worker2 = _worker(fake_omp, tmp_path)
    await worker2.start()
    async with aclosing(worker2.events()) as events:
        async for event in events:
            if event["type"] == "form":
                worker2.cancel_form("ui_1")
            elif event["type"] == "settled":
                break
    assert marker2.read_text() == "cancelled"


async def test_steer_follow_up_interrupt(fake_omp: Path, tmp_path: Path,
                                         monkeypatch) -> None:
    records = tmp_path / "records.json"
    monkeypatch.setenv("FAKE_RECORDS", str(records))
    worker = _worker(fake_omp, tmp_path)
    await worker.start()
    async with aclosing(worker.events()) as events:
        async for event in events:
            if event["type"] == "form":
                worker.steer("focus")
                worker.follow_up("more")
                worker.interrupt()
                break
    assert json.loads(records.read_text()) == ["steer", "follow_up", "abort"]


async def test_run_returns_completed(fake_omp: Path, tmp_path: Path,
                                     monkeypatch) -> None:
    monkeypatch.setenv("FAKE_NO_FORM", "1")
    worker = _worker(fake_omp, tmp_path)
    assert await worker.run() == "completed"


async def test_cancel_sends_abort(fake_omp: Path, tmp_path: Path,
                                  monkeypatch) -> None:
    monkeypatch.setenv("FAKE_NO_FORM", "1")
    abort_marker = tmp_path / "abort.txt"
    monkeypatch.setenv("FAKE_ABORT", str(abort_marker))
    worker = _worker(fake_omp, tmp_path)
    await worker.start()

    async def drain() -> None:
        async for _ in worker.events():
            pass

    task = asyncio.create_task(drain())
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert abort_marker.read_text() == "abort"


async def test_send_before_start_raises(tmp_path: Path) -> None:
    worker = _worker(Path("/nonexistent-omp"), tmp_path)
    with pytest.raises(RuntimeError):
        worker.steer("too early")
