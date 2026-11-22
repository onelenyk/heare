"""Tests for read-only Web Microscope and Telegram pocket bridge."""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest

from sasori.channels.telegram import TelegramBridge
from sasori.core.loop import SasoriCore
from sasori.core.state import InstanceCapsule, atomic_write_json
from sasori.microscope.server import build_snapshot, create_microscope_server


def test_microscope_snapshot_and_http_endpoints(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-1"
    capsule = InstanceCapsule(run_dir / "instance")
    core = SasoriCore(capsule)
    core.memory.ingest_episode("ep-1", "Лишаємось на Coolify.", created_at=10.0)
    core.memory.upsert_fact("infra.hosting", "Coolify", episode_id="ep-1", valid_from=10.0)
    core.memory.record_lesson("timeout", "Check health endpoint first.")
    (capsule.puppets_dir / "slug.py").write_text("print('{}')\n", encoding="utf-8")
    core.capsule.append_chronicle("dream", {"facts": 1})
    core.close()

    atomic_write_json(
        run_dir / "scorecard.json",
        {"all_passed": True, "evals": [{"name": "Eval 1", "passed": True, "metrics": {}}]},
    )

    snap = build_snapshot(run_dir)
    assert snap["active_facts"] == {"infra.hosting": "Coolify"}
    assert snap["puppets"] == ["slug.py"]
    assert snap["db_counts"] == {"episodes": 1, "active_facts": 1, "lessons": 1}

    srv = create_microscope_server(run_dir, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        html = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5.0).read().decode()
        assert "Sasori Microscope" in html
        api = json.loads(
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/snapshot", timeout=5.0)
            .read()
            .decode()
        )
        assert api["active_facts"] == {"infra.hosting": "Coolify"}
        assert api["scorecard"]["all_passed"] is True
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.asyncio
async def test_telegram_bridge_allowlist_and_reply_routing(tmp_path: Path) -> None:
    capsule = InstanceCapsule(tmp_path / "tg-inst")
    core = SasoriCore(capsule)
    core.memory.ingest_episode("ep-h", "Лишаємось на Coolify.", created_at=10.0)
    core.memory.upsert_fact("infra.hosting", "Coolify", episode_id="ep-h", valid_from=10.0)

    sent: list[tuple[str, dict[str, object]]] = []
    updates = [
        {
            "update_id": 100,
            "message": {"from": {"id": 999999}, "chat": {"id": 999999}, "text": "Який хостинг?"},
        },
        {
            "update_id": 101,
            "message": {"from": {"id": 4242}, "chat": {"id": 4242}, "text": "Який хостинг?"},
        },
    ]

    def fake_transport(method: str, payload: dict[str, object]) -> dict[str, object]:
        if method == "getUpdates":
            return {"ok": True, "result": updates}
        sent.append((method, payload))
        return {"ok": True}

    bridge = TelegramBridge(
        token="dummy-tg-token",
        allowed_user_id=4242,
        core=core,
        transport=fake_transport,
    )
    try:
        next_offset = await bridge.poll_once(offset=100)
        assert next_offset == 102
        # Unauthorized user 999999 ignored; only user 4242 receives reply
        assert len(sent) == 1
        assert sent[0][0] == "sendMessage"
        assert sent[0][1]["chat_id"] == 4242
        assert "Coolify" in str(sent[0][1]["text"])
    finally:
        core.close()
