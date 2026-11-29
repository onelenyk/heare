"""Tests for read-only Web Microscope and Telegram pocket bridge."""

from __future__ import annotations

import http.client
import json
import threading
import urllib.error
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
        arena_html = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5.0).read().decode()
        assert "Sasori Arena" in arena_html
        arena_css = urllib.request.urlopen(f"http://127.0.0.1:{port}/static/arena.css", timeout=5.0)
        assert arena_css.status == 200
        arena_js = urllib.request.urlopen(f"http://127.0.0.1:{port}/static/arena.js", timeout=5.0)
        assert arena_js.status == 200

        html = urllib.request.urlopen(f"http://127.0.0.1:{port}/lab", timeout=5.0).read().decode()
        assert "Sasori Core — Technical Playground" in html
        css = urllib.request.urlopen(f"http://127.0.0.1:{port}/static/styles.css", timeout=5.0)
        assert css.status == 200
        js = urllib.request.urlopen(f"http://127.0.0.1:{port}/static/app.js", timeout=5.0)
        js_text = js.read().decode()
        assert js.status == 200
        assert "btn-lang-uk" in html
        assert "setLang('uk')" in html
        assert "stepGoal" in js_text

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
        try:
            conn.request("GET", "/static/../server.py")
            trav_resp = conn.getresponse()
            assert trav_resp.status == 404
        finally:
            conn.close()

        assert "slug.py" in snap["puppet_code"]  # type: ignore[operator]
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


def test_microscope_interactive_chat_dream_and_sim_day(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-interactive"
    srv = create_microscope_server(run_dir, host="127.0.0.1", port=0, interactive=True)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # 1. Focused mumbling -> silent
        req1 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/chat",
            data=json.dumps({"text": "Я переїхав до Чернівців.", "addressed": False, "user_focused": True}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res1 = json.loads(urllib.request.urlopen(req1, timeout=5.0).read().decode())
        assert res1["mode"] == "silent"
        snap1 = json.loads(
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/snapshot", timeout=5.0)
            .read()
            .decode()
        )
        assert snap1["budget"]["spent_fast_usd"] == 0.0

        # 2. Dream cycle -> extracts Чернівці
        req2 = urllib.request.Request(f"http://127.0.0.1:{port}/api/dream", data=b"{}", method="POST")
        res2 = json.loads(urllib.request.urlopen(req2, timeout=5.0).read().decode())
        assert res2["extracted_facts"] >= 1
        assert res2["active_facts"]["user.city"] == "Чернівці"

        # 3. Direct question -> replies using updated fact
        req3 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/chat",
            data=json.dumps({"text": "Де я зараз живу?", "addressed": True}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res3 = json.loads(urllib.request.urlopen(req3, timeout=5.0).read().decode())
        assert res3["mode"] == "reply"
        assert "Чернівці" in res3["reply"]

        # 4. Synthetic long-term goal + sim-tick + sim-day + sim-week
        req_g = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/goal",
            data=json.dumps({"goal": "Перевіряти навички в puppets/", "why": "Тест"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res_g = json.loads(urllib.request.urlopen(req_g, timeout=5.0).read().decode())
        assert res_g["ok"] is True

        (run_dir / "puppets" / "double.py").write_text(
            "import json, sys\nd = json.loads(sys.stdin.read() or '{}')\nprint(json.dumps({'ok': True, 'val': len(d.get('numbers', []))}))\n",
            encoding="utf-8",
        )

        req_t = urllib.request.Request(f"http://127.0.0.1:{port}/api/sim-tick", data=b"{}", method="POST")
        res_t = json.loads(urllib.request.urlopen(req_t, timeout=5.0).read().decode())
        assert res_t["virtual_hour"] == 10
        assert res_t["intents"][0]["status"] == "done"

        req4 = urllib.request.Request(f"http://127.0.0.1:{port}/api/sim-day", data=b"{}", method="POST")
        res4 = json.loads(urllib.request.urlopen(req4, timeout=5.0).read().decode())
        assert res4["day"] == 2
        assert res4["episodes_added"] == 2

        req_w = urllib.request.Request(f"http://127.0.0.1:{port}/api/sim-week", data=b"{}", method="POST")
        res_w = json.loads(urllib.request.urlopen(req_w, timeout=5.0).read().decode())
        assert res_w["virtual_day"] == 9

        # 5. Run puppet safely & block path traversal
        req_p = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/run-puppet",
            data=json.dumps({"name": "double.py", "payload": {"numbers": [1, 2]}}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res_p = json.loads(urllib.request.urlopen(req_p, timeout=5.0).read().decode())
        assert res_p["result"]["val"] == 2

        req_bad = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/run-puppet",
            data=json.dumps({"name": "../secret.py", "payload": {}}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req_bad, timeout=5.0)
        assert exc_info.value.code == 400

        # 6. Live /api/config updates AttentionEngine knobs & reflects in /api/snapshot
        req_cfg = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config",
            data=json.dumps({"base_tact": 0.62, "unanswered_outreaches": 2}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res_cfg = json.loads(urllib.request.urlopen(req_cfg, timeout=5.0).read().decode())
        assert res_cfg["ok"] is True
        assert res_cfg["changes"]["base_tact"] == 0.62
        assert res_cfg["changes"]["unanswered_outreaches"] == 2

        snap_after_cfg = json.loads(
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/snapshot", timeout=5.0)
            .read()
            .decode()
        )
        assert snap_after_cfg["attention"]["base_tact"] == 0.62
        assert snap_after_cfg["attention"]["unanswered_outreaches"] == 2
        assert snap_after_cfg["attention"]["thresholds"]["normal"] == 0.78
        assert isinstance(snap_after_cfg["fact_history"], list)

        # 7. Critical breakthrough when urgency=0.98 overrides user_focused & addressed=False
        req_crit = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/chat",
            data=json.dumps(
                {
                    "text": "CRITICAL alert: disk full!",
                    "person": True,
                    "addressed": False,
                    "user_focused": True,
                    "urgency": 0.98,
                }
            ).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res_crit = json.loads(urllib.request.urlopen(req_crit, timeout=5.0).read().decode())
        assert res_crit["mode"] == "reply"
        assert res_crit["trace"]["attention_gate"]["speak_allowed"] is True
        assert "CRITICAL_URGENCY" in res_crit["trace"]["attention_gate"]["gate_reason"]

        # 8. Self-echo guard (person=False -> silent)
        req_echo = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/chat",
            data=json.dumps(
                {
                    "text": "Own voice echo",
                    "person": False,
                    "addressed": False,
                    "urgency": 0.6,
                }
            ).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res_echo = json.loads(urllib.request.urlopen(req_echo, timeout=5.0).read().decode())
        assert res_echo["mode"] == "silent"
        assert res_echo["trace"]["attention_gate"]["speak_allowed"] is False
        assert "self-echo" in res_echo["trace"]["attention_gate"]["gate_reason"]

        # 9. Honest multi-step intent: unknown goal enters 'waiting' (ask_user), resolves to 'done' once learned
        req_nazar = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/goal",
            data=json.dumps({"goal": "Дізнатись хто такий Назар.", "why": "Test"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res_nazar = json.loads(urllib.request.urlopen(req_nazar, timeout=5.0).read().decode())
        nazar_id = res_nazar["intent"]["id"]

        req_step1 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/step-goal", data=b"{}", method="POST"
        )
        res_step1 = json.loads(urllib.request.urlopen(req_step1, timeout=5.0).read().decode())
        assert res_step1["step"]["action"] == "ask_user"
        nazar_obj1 = next(it for it in res_step1["intents"] if it["id"] == nazar_id)
        assert nazar_obj1["status"] == "waiting"

        req_info = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/chat",
            data=json.dumps(
                {
                    "text": "Назар — мій колега з Києва.",
                    "addressed": False,
                    "user_focused": True,
                }
            ).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req_info, timeout=5.0).read()

        req_step2 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/step-goal", data=b"{}", method="POST"
        )
        res_step2 = json.loads(urllib.request.urlopen(req_step2, timeout=5.0).read().decode())
        nazar_obj2 = next(it for it in res_step2["intents"] if it["id"] == nazar_id)
        assert nazar_obj2["status"] == "done"
        assert len(nazar_obj2["steps"]) == 2

        # 10. Side-by-side Arena /api/compare + /api/compare/reset
        req_cmp1 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/compare",
            data=json.dumps(
                {
                    "text": "Ugh, another flaky test!",
                    "variants": ["raw_stateless", "raw_history", "sasori_core"],
                    "addressed": False,
                    "user_focused": True,
                }
            ).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res_cmp1 = json.loads(urllib.request.urlopen(req_cmp1, timeout=5.0).read().decode())
        assert res_cmp1["ok"] is True
        assert res_cmp1["results"]["raw_stateless"]["mode"] == "reply"
        assert res_cmp1["results"]["raw_history"]["mode"] == "reply"
        assert res_cmp1["results"]["sasori_core"]["mode"] == "silent"
        assert res_cmp1["results"]["sasori_core"]["cost_usd"] == 0.0

        req_cmp2 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/compare",
            data=json.dumps(
                {
                    "text": "Hello!",
                    "variants": ["raw_stateless", "raw_history", "sasori_core"],
                    "addressed": True,
                    "user_focused": False,
                }
            ).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res_cmp2 = json.loads(urllib.request.urlopen(req_cmp2, timeout=5.0).read().decode())
        assert res_cmp2["results"]["raw_stateless"]["mode"] == "reply"
        assert res_cmp2["results"]["raw_history"]["mode"] == "reply"
        assert res_cmp2["results"]["sasori_core"]["mode"] == "reply"

        req_rst = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/compare/reset", data=b"{}", method="POST"
        )
        res_rst = json.loads(urllib.request.urlopen(req_rst, timeout=5.0).read().decode())
        assert res_rst == {"ok": True}

        # 11. Proactive tick fires on unresolved focused mumble once user leaves focus
        req_mumble = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/compare",
            data=json.dumps(
                {
                    "text": "Не забути перевірити бекапи після релізу.",
                    "variants": ["sasori_core"],
                    "addressed": False,
                    "user_focused": True,
                }
            ).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req_mumble, timeout=5.0).read()

        req_pro_busy = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/proactive-tick",
            data=json.dumps({"user_focused": True}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res_busy = json.loads(urllib.request.urlopen(req_pro_busy, timeout=5.0).read().decode())
        assert res_busy["outreaches"]["sasori_core"] == []

        req_pro_free = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/proactive-tick",
            data=json.dumps({"user_focused": False}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res_free = json.loads(urllib.request.urlopen(req_pro_free, timeout=5.0).read().decode())
        assert len(res_free["outreaches"]["sasori_core"]) == 1
        assert "бекапи" in res_free["outreaches"]["sasori_core"][0]["reply"]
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
