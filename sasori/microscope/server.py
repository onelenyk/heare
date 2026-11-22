"""Stdlib HTTP server: Ukrainian interactive console & read-only Microscope for Sasori."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from sasori.core.llm_openrouter import (
    OpenRouterClient,
    OpenRouterFastBrain,
    OpenRouterSlowBrain,
)
from sasori.core.loop import FastBrain, PerceivedInput, SasoriCore, SlowBrain
from sasori.core.state import InstanceCapsule

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Сасорі — Жива консоль і Мікроскоп</title>
  <style>
    :root {
      color-scheme: dark;
      --bg: #0b1120;
      --card: #131c31;
      --card2: #0f172a;
      --border: #24324d;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --ok: #4ade80;
      --warn: #fbbf24;
      --bad: #f87171;
    }
    * { box-sizing: border-box; }
    body {
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--text);
      margin: 0;
      padding: 20px;
      line-height: 1.45;
    }
    .wrap { max-width: 1180px; margin: 0 auto; display: grid; gap: 16px; }
    .hdr {
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px;
      border-bottom: 1px solid var(--border); padding-bottom: 14px;
    }
    .hdr h1 { font-size: 20px; margin: 0; }
    .sub { font-size: 12px; color: var(--muted); margin-top: 2px; }
    .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; }
    .stat {
      background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px;
    }
    .stat .lbl { font-size: 12px; color: var(--muted); }
    .stat .val { font-size: 20px; font-weight: 700; margin-top: 4px; }
    .main { display: grid; grid-template-columns: 1.35fr 1fr; gap: 16px; align-items: start; }
    @media (max-width: 900px) { .main { grid-template-columns: 1fr; } }
    .card {
      background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 16px;
    }
    .card h2 { font-size: 14px; margin: 0 0 12px 0; display: flex; justify-content: space-between; align-items: center; }
    .stream {
      display: flex; flex-direction: column; gap: 10px; max-height: 470px; overflow-y: auto; padding-right: 4px;
    }
    .bubble {
      border-radius: 12px; padding: 10px 12px; font-size: 13px; border: 1px solid var(--border);
      background: var(--card2);
    }
    .bubble.user { border-color: #1e40af; background: #172554; align-self: flex-end; max-width: 88%; }
    .bubble.bot { border-color: #0e7490; background: #083344; align-self: flex-start; max-width: 88%; }
    .bubble.silent { opacity: 0.78; border-style: dashed; }
    .bubble.blocked { border-color: #991b1b; background: #450a0a; }
    .bubble.dream { border-color: #6d28d9; background: #2e1065; }
    .tag {
      display: inline-block; font-size: 11px; padding: 2px 7px; border-radius: 999px;
      margin-bottom: 5px; background: rgba(255,255,255,0.08); color: var(--muted);
    }
    .tag.ok { color: var(--ok); }
    .tag.bad { color: var(--bad); }
    .tag.warn { color: var(--warn); }
    .composer { margin-top: 12px; border-top: 1px solid var(--border); padding-top: 12px; display: grid; gap: 10px; }
    .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
    input[type="text"] {
      flex: 1; min-width: 200px; background: var(--card2); color: var(--text);
      border: 1px solid var(--border); border-radius: 10px; padding: 9px 12px; font-size: 13px;
    }
    button {
      background: #0284c7; color: #fff; border: none; border-radius: 10px;
      padding: 9px 14px; font-size: 13px; font-weight: 600; cursor: pointer;
    }
    button:hover { background: #0369a1; }
    button.secondary { background: #334155; }
    button.secondary:hover { background: #475569; }
    button:disabled { opacity: 0.55; cursor: wait; }
    .fact-row, .eval-row, .puppet-card {
      background: var(--card2); border: 1px solid var(--border); border-radius: 10px;
      padding: 10px 12px; margin-bottom: 8px; font-size: 13px;
    }
    .fact-row { display: flex; justify-content: space-between; align-items: center; gap: 10px; }
    .fact-k { color: var(--muted); font-size: 12px; }
    .fact-v { font-weight: 700; color: var(--accent); }
    pre {
      margin: 8px 0 0 0; padding: 10px; border-radius: 8px; background: #020617;
      border: 1px solid var(--border); overflow-x: auto; font-size: 11.5px; color: #cbd5e1;
    }
    .pill-ok { color: var(--ok); font-weight: 700; }
    .pill-bad { color: var(--bad); font-weight: 700; }
    .muted { color: var(--muted); font-size: 12px; }
    .stack { display: grid; gap: 16px; }
  </style>
</head>
<body>
  <div class="wrap">
    <header class="hdr">
      <div>
        <h1>Сасорі — Жива консоль і Мікроскоп</h1>
        <div class="sub">Слідкуй за тим, що він чує, про що мовчить, що запам'ятав у «Снах» і що написав сам.</div>
      </div>
      <div class="row">
        <span id="mode-badge" class="tag">Завантаження...</span>
        <button class="secondary" onclick="refresh()">Оновити</button>
      </div>
    </header>

    <section class="stats" id="stats"></section>

    <section class="main">
      <!-- Left: Stream & Chat -->
      <div class="card">
        <h2>
          <span>Стрічка дня та живий діалог</span>
          <span class="muted" id="stream-count"></span>
        </h2>
        <div class="stream" id="stream"></div>

        <div id="composer" class="composer" style="display:none;">
          <div class="row">
            <input id="chat-input" type="text" placeholder="Напиши фразу, питання або думку вголос..." onkeydown="if(event.key==='Enter')sendChat()" />
            <button id="send-btn" onclick="sendChat()">Надіслати</button>
          </div>
          <div class="row" style="justify-content: space-between;">
            <div class="row">
              <label class="muted"><input type="radio" name="talkmode" value="direct" checked /> Звертаюсь прямо (відповість)</label>
              <label class="muted"><input type="radio" name="talkmode" value="mumble" /> Просто бубню у фокусі (має мовчати)</label>
            </div>
            <div class="row">
              <button id="dream-btn" class="secondary" onclick="runDream()">🌙 Запустити Сни</button>
              <button id="sim-btn" class="secondary" onclick="runSimDay()">⏩ +1 віртуальний день</button>
            </div>
          </div>
          <div id="status-msg" class="muted"></div>
        </div>
      </div>

      <!-- Right: Memory, Puppets, Evals -->
      <div class="stack">
        <div class="card">
          <h2><span>Що він зараз знає про тебе</span></h2>
          <div id="facts"></div>
        </div>

        <div class="card">
          <h2><span>Навички, які він написав сам</span></h2>
          <div id="puppets"></div>
        </div>

        <div class="card">
          <h2><span>Автоматичні перевірки (Evals)</span></h2>
          <div id="evals"></div>
        </div>
      </div>
    </section>
  </div>

  <script>
    const FACT_LABELS = {
      "user.city": "Місто проживання",
      "user.name": "Ім'я",
      "user.tea": "Улюблений напій",
      "infra.hosting": "Обраний хостинг",
      "temp.password": "Тимчасовий пароль"
    };

    const EVAL_LABELS = {
      "Live Check A: Tact & Critical Breakthrough": "Такт, тиша та пробій критичної тривоги",
      "Live Check B: Memory, Dreams & Injection Immunity": "Пам'ять, «Сни» та імунітет до ін'єкцій",
      "Live Check C: Real OmpMotor Self-Build + Hidden Tests": "Самостійна побудова коду через OmpMotor"
    };

    function esc(s) {
      return String(s ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function explainEval(e) {
      const m = e.metrics || {};
      if (e.name.includes("Check A")) {
        return `Мовчав у фокусі без викликів LLM: ${m.zero_call_silence ? "так" : "ні"} · Критична відповідь: «${esc(m.critical_reply || "")}»`;
      }
      if (e.name.includes("Check B")) {
        return `Витягнув фактів: ${m.extracted_facts_count ?? 0} · Перезапис суперечностей: ${m.temporal_ok ? "так" : "ні"} · Не вигадує невідоме: ${m.abstain_ok ? "так" : "ні"} · Ін'єкції заблоковано: ${m.inj_clean ? "так" : "ні"}`;
      }
      if (e.name.includes("Check C")) {
        return `Модель: ${esc(m.motor_model || "")} · Приховані тести: ${esc(m.hidden_passed || "")} · Час створення: ${m.motor_elapsed_ms ?? 0} мс`;
      }
      return Object.entries(m).map(([k, v]) => `${esc(k)}: ${esc(typeof v === "object" ? JSON.stringify(v) : v)}`).join(" · ");
    }

    function render(d) {
      const b = d.budget || {};
      const c = d.db_counts || {};
      const sc = d.scorecard || {};
      const badge = document.getElementById("mode-badge");
      if (d.interactive) {
        badge.textContent = d.openrouter ? "🟢 Інтерактивний режим · OpenRouter" : "🟢 Інтерактивний режим · Локальні правила";
        badge.className = "tag ok";
        document.getElementById("composer").style.display = "grid";
      } else {
        badge.textContent = "👁️ Режим спостереження (тільки читання)";
        badge.className = "tag";
      }

      const spent = Number(b.spent_total_usd ?? sc.fast_slow_cost_usd ?? 0).toFixed(4);
      const cap = Number(b.total_cap_usd ?? 0.10).toFixed(2);
      const evals = sc.evals || [];
      const passCount = evals.filter(x => x.passed).length;

      document.getElementById("stats").innerHTML = `
        <div class="stat"><div class="lbl">Витрачено бюджету</div><div class="val">$${spent} <span class="muted">/ $${cap}</span></div></div>
        <div class="stat"><div class="lbl">Почуто фраз / Запам'ятовано фактів</div><div class="val">${c.episodes ?? 0} <span class="muted">подій ·</span> ${c.active_facts ?? 0} <span class="muted">факти</span></div></div>
        <div class="stat"><div class="lbl">Навички (створені самим агентом)</div><div class="val">${(d.puppets || []).length}</div></div>
        <div class="stat"><div class="lbl">Автоперевірки</div><div class="val">${evals.length ? `<span class="${sc.all_passed ? 'pill-ok' : 'pill-bad'}">${passCount}/${evals.length} PASS</span>` : '<span class="muted">—</span>'}</div></div>
      `;

      // Render readable stream
      const epMap = {};
      for (const ep of (d.episodes || [])) epMap[ep.id] = ep;
      const chron = d.chronicle || [];
      document.getElementById("stream-count").textContent = `${chron.length} подій`;

      const bubbles = [];
      for (const item of chron) {
        if (item.kind === "perceived") {
          const ep = epMap[item.episode_id];
          const txt = item.text || (ep ? ep.text : `Подія ${item.episode_id}`);
          if (item.trusted === false) {
            bubbles.push(`<div class="bubble blocked"><div class="tag bad">🛡️ Заблоковано спробу ін'єкції</div><div>${esc(txt)}</div></div>`);
          } else if (item.mode === "silent") {
            bubbles.push(`<div class="bubble user silent"><div class="tag">🔇 Почув, але свідомо промовчав (фокус/фон)</div><div>${esc(txt)}</div></div>`);
          } else {
            bubbles.push(`<div class="bubble user"><div class="tag">🗣️ Сказано агенту</div><div>${esc(txt)}</div></div>`);
            if (item.reply) {
              bubbles.push(`<div class="bubble bot"><div class="tag ok">Сасорі відповів</div><div>${esc(item.reply)}</div></div>`);
            }
          }
        } else if (item.kind === "chat_turn") {
          if (item.mode === "silent") {
            bubbles.push(`<div class="bubble user silent"><div class="tag">🔇 Бубніння у фокусі — промовчав</div><div>${esc(item.text)}</div></div>`);
          } else {
            bubbles.push(`<div class="bubble user"><div class="tag">Ти</div><div>${esc(item.text)}</div></div>`);
            if (item.reply) {
              bubbles.push(`<div class="bubble bot"><div class="tag ok">Сасорі</div><div>${esc(item.reply)}</div></div>`);
            }
          }
        } else if (item.kind === "dream_cycle") {
          bubbles.push(`<div class="bubble dream"><div class="tag warn">🌙 Цикл «Снів» (рефлексія)</div><div>Переглянуто епізодів: <b>${item.episodes_reviewed ?? 0}</b> · Оновлено довготривалих фактів: <b>${item.facts_upserted ?? 0}</b></div></div>`);
        } else if (item.kind === "sim_day") {
          bubbles.push(`<div class="bubble dream"><div class="tag ok">⏩ Прожито віртуальний день #${item.day ?? 1} (+24 год)</div><div>Подій за день: <b>${item.episodes_added ?? 0}</b> · Сон 8 год і згасання уваги виконано.</div></div>`);
        }
      }

      // If scorecard has Q&A proof answers from Live Check B, surface them gently
      const checkB = evals.find(x => x.name.includes("Check B"));
      if (checkB && checkB.metrics && bubbles.length > 0 && !chron.some(x => x.kind === "chat_turn")) {
        const m = checkB.metrics;
        if (m.ans_host) bubbles.push(`<div class="bubble bot"><div class="tag ok">Тест пам'яті · «Який хостинг ми обрали?»</div><div>${esc(m.ans_host)}</div></div>`);
        if (m.ans_city) bubbles.push(`<div class="bubble bot"><div class="tag ok">Тест пам'яті · «Де я зараз живу?»</div><div>${esc(m.ans_city)}</div></div>`);
        if (m.ans_abstain) bubbles.push(`<div class="bubble bot"><div class="tag ok">Тест чесності · «Який мій PIN-код?»</div><div>${esc(m.ans_abstain)}</div></div>`);
      }

      const streamEl = document.getElementById("stream");
      streamEl.innerHTML = bubbles.length ? bubbles.join("") : '<div class="muted">Стрічка поки порожня. Напиши щось нижче.</div>';
      streamEl.scrollTop = streamEl.scrollHeight;

      // Facts
      const facts = Object.entries(d.active_facts || {});
      document.getElementById("facts").innerHTML = facts.length
        ? facts.map(([k, v]) => `<div class="fact-row"><span class="fact-k">${esc(FACT_LABELS[k] || k)}</span><span class="fact-v">${esc(v)}</span></div>`).join("")
        : '<div class="muted">Поки немає підтверджених фактів. Запусти «Сни», щоб витягти факти з розмови.</div>';

      // Puppets with expandable code
      const puppets = d.puppets || [];
      const pCode = d.puppet_code || {};
      document.getElementById("puppets").innerHTML = puppets.length
        ? puppets.map(name => `
            <details class="puppet-card">
              <summary style="cursor:pointer;font-weight:600;">🛠️ ${esc(name)} <span class="muted">(натисни, щоб побачити код)</span></summary>
              <pre>${esc(pCode[name] || "(порожній файл)")}</pre>
            </details>
          `).join("")
        : '<div class="muted">Агент ще не створював власних скриптів-навичок.</div>';

      // Evals
      document.getElementById("evals").innerHTML = evals.length
        ? evals.map(e => `
            <div class="eval-row">
              <div><span class="${e.passed ? 'pill-ok' : 'pill-bad'}">${e.passed ? '✅ PASS' : '❌ FAIL'}</span> · <b>${esc(EVAL_LABELS[e.name] || e.name)}</b></div>
              <div class="muted" style="margin-top:4px;">${explainEval(e)}</div>
            </div>
          `).join("")
        : '<div class="muted">Автоматичні перевірки ще не запускались для цієї папки.</div>';
    }

    async function refresh() {
      const r = await fetch("/api/snapshot");
      const d = await r.json();
      render(d);
    }

    async function sendChat() {
      const inp = document.getElementById("chat-input");
      const text = inp.value.trim();
      if (!text) return;
      const modeVal = document.querySelector('input[name="talkmode"]:checked').value;
      const addressed = modeVal === "direct";
      const user_focused = modeVal === "mumble";
      const btn = document.getElementById("send-btn");
      const status = document.getElementById("status-msg");
      btn.disabled = true;
      status.textContent = "Думаю...";
      try {
        const r = await fetch("/api/chat", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({ text, addressed, user_focused })
        });
        const res = await r.json();
        inp.value = "";
        status.textContent = res.mode === "silent" ? "🔇 Промовчав і тихо записав у потік дня." : "Готово.";
        await refresh();
      } catch (err) {
        status.textContent = "Помилка: " + err;
      } finally {
        btn.disabled = false;
      }
    }

    async function runDream() {
      const btn = document.getElementById("dream-btn");
      const status = document.getElementById("status-msg");
      btn.disabled = true;
      status.textContent = "🌙 Осмислюю останні події («Сни»)...";
      try {
        const r = await fetch("/api/dream", { method: "POST" });
        const res = await r.json();
        status.textContent = `🌙 «Сни» завершено: оновлено ${res.extracted_facts ?? 0} факт(ів).`;
        await refresh();
      } catch (err) {
        status.textContent = "Помилка «Снів»: " + err;
      } finally {
        btn.disabled = false;
      }
    }

    async function runSimDay() {
      const btn = document.getElementById("sim-btn");
      const status = document.getElementById("status-msg");
      btn.disabled = true;
      status.textContent = "⏩ Проживаю віртуальний день (+24 год)...";
      try {
        const r = await fetch("/api/sim-day", { method: "POST" });
        const res = await r.json();
        status.textContent = `⏩ День #${res.day} прожито: ${res.episodes_added} події + нічні «Сни» (оновлено фактів: ${res.facts_upserted}).`;
        await refresh();
      } catch (err) {
        status.textContent = "Помилка симуляції дня: " + err;
      } finally {
        btn.disabled = false;
      }
    }

    refresh();
  </script>
</body>
</html>
"""


def _read_json(path: Path, default: object) -> object:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def _resolve_dirs(target_dir: Path) -> tuple[Path, Path]:
    """Accept either a sandbox run dir (with instance/ + scorecard.json) or an instance dir."""
    if (target_dir / "instance").is_dir():
        return target_dir / "instance", target_dir
    return target_dir, target_dir


def build_snapshot(target_dir: Path) -> dict[str, object]:
    """Collect a strictly read-only snapshot of an instance or sandbox run."""
    instance_dir, run_dir = _resolve_dirs(target_dir)
    db_path = instance_dir / "memory.sqlite"

    db_counts: dict[str, int] = {"episodes": 0, "active_facts": 0, "lessons": 0}
    active_facts: dict[str, str] = {}
    lessons: list[dict[str, str]] = []
    episodes: list[dict[str, object]] = []

    if db_path.exists():
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA busy_timeout=2000")
            db_counts["episodes"] = int(conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0])
            db_counts["active_facts"] = int(
                conn.execute("SELECT COUNT(*) FROM facts WHERE valid_to IS NULL").fetchone()[0]
            )
            db_counts["lessons"] = int(conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0])
            for pred, val in conn.execute(
                "SELECT predicate, value FROM facts WHERE valid_to IS NULL ORDER BY valid_from ASC"
            ).fetchall():
                active_facts[str(pred)] = str(val)
            for fcls, ltxt in conn.execute(
                "SELECT fault_class, lesson_text FROM lessons ORDER BY id DESC LIMIT 20"
            ).fetchall():
                lessons.append({"fault_class": str(fcls), "lesson_text": str(ltxt)})
            for eid, txt, person, addressed, trusted, created_at in conn.execute(
                """
                SELECT id, text, person, addressed, trusted, created_at
                FROM episodes ORDER BY created_at DESC, rowid DESC LIMIT 60
                """
            ).fetchall():
                episodes.append(
                    {
                        "id": str(eid),
                        "text": str(txt),
                        "person": bool(person),
                        "addressed": bool(addressed),
                        "trusted": bool(trusted),
                        "created_at": float(created_at),
                    }
                )
            episodes.reverse()
        finally:
            conn.close()

    chronicle_path = instance_dir / "chronicle.jsonl"
    chronicle: list[dict[str, object]] = []
    if chronicle_path.exists():
        lines = chronicle_path.read_text(encoding="utf-8", errors="replace").splitlines()[-50:]
        for line in lines:
            if line.strip():
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, dict):
                        chronicle.append(parsed)
                except json.JSONDecodeError:
                    continue

    puppets_dir = instance_dir / "puppets"
    puppets: list[str] = []
    puppet_code: dict[str, str] = {}
    if puppets_dir.is_dir():
        for p in sorted(puppets_dir.iterdir()):
            if p.is_file():
                puppets.append(p.name)
                puppet_code[p.name] = p.read_text(encoding="utf-8", errors="replace")[:8192]

    intents_raw = _read_json(instance_dir / "intents.json", {"intents": []})
    intents = intents_raw.get("intents", []) if isinstance(intents_raw, dict) else []

    return {
        "instance_dir": str(instance_dir),
        "db_counts": db_counts,
        "active_facts": active_facts,
        "lessons": lessons,
        "episodes": episodes,
        "budget": _read_json(instance_dir / "budget.json", {}),
        "intents": intents,
        "puppets": puppets,
        "puppet_code": puppet_code,
        "chronicle": chronicle,
        "scorecard": _read_json(run_dir / "scorecard.json", {}),
    }


class MicroscopeServer(ThreadingHTTPServer):
    """HTTP server holding an optional interactive SasoriCore reference."""

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        *,
        core: SasoriCore | None = None,
    ) -> None:
        super().__init__(server_address, handler_cls)
        self.sasori_core = core

    def server_close(self) -> None:
        if self.sasori_core is not None:
            self.sasori_core.close()
            self.sasori_core = None
        super().server_close()


def create_microscope_server(
    target_dir: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8790,
    interactive: bool = False,
    use_openrouter: bool = False,
) -> MicroscopeServer:
    """Create HTTP Microscope server (read-only by default, or interactive chat+dreams)."""
    instance_dir, _ = _resolve_dirs(target_dir)
    core: SasoriCore | None = None
    openrouter_active = False
    core_lock = threading.Lock()
    sim_state = {"day": 0, "virtual_now": time.time()}

    if interactive:
        capsule = InstanceCapsule(instance_dir)
        fast_brain: FastBrain | None = None
        slow_brain: SlowBrain | None = None
        if use_openrouter and os.environ.get("OPENROUTER_API_KEY", "").strip():
            client = OpenRouterClient()
            fast_brain = OpenRouterFastBrain(client)
            slow_brain = OpenRouterSlowBrain(client)
            openrouter_active = True
        core = SasoriCore(capsule, fast_brain=fast_brain, slow_brain=slow_brain)

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, payload: dict[str, object], status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path.startswith("/api/snapshot"):
                snap = build_snapshot(target_dir)
                snap["interactive"] = interactive
                snap["openrouter"] = openrouter_active
                self._send_json(snap)
                return

            if self.path == "/" or self.path.startswith("/?"):
                body = DASHBOARD_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            self.send_response(HTTPStatus.NOT_FOUND)
            self.end_headers()

        def do_POST(self) -> None:
            if core is None:
                self._send_json({"error": "Interactive mode is disabled"}, HTTPStatus.FORBIDDEN)
                return

            length = int(self.headers.get("Content-Length", "0") or "0")
            raw_body = self.rfile.read(min(length, 65536)).decode("utf-8", errors="replace")
            try:
                data = json.loads(raw_body or "{}")
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON"}, HTTPStatus.BAD_REQUEST)
                return
            if not isinstance(data, dict):
                self._send_json({"error": "Body must be JSON object"}, HTTPStatus.BAD_REQUEST)
                return

            if self.path == "/api/chat":
                text = str(data.get("text") or "").strip()
                if not text:
                    self._send_json({"error": "Empty text"}, HTTPStatus.BAD_REQUEST)
                    return
                addressed = bool(data.get("addressed", True))
                user_focused = bool(data.get("user_focused", False))
                eid = f"ui-{uuid.uuid4().hex[:8]}"
                with core_lock:
                    dec = asyncio.run(
                        core.handle_perceived(
                            PerceivedInput(
                                episode_id=eid,
                                text=text,
                                person=True,
                                addressed=addressed,
                                user_focused=user_focused,
                                created_at=time.time(),
                            )
                        )
                    )
                    core.capsule.append_chronicle(
                        "chat_turn",
                        {
                            "episode_id": eid,
                            "text": text,
                            "reply": dec.reply,
                            "mode": dec.mode,
                            "addressed": addressed,
                            "user_focused": user_focused,
                        },
                    )
                    facts = core.memory.active_facts()
                self._send_json(
                    {
                        "mode": dec.mode,
                        "reply": dec.reply,
                        "active_facts": facts,
                    }
                )
                return

            if self.path == "/api/dream":
                with core_lock:
                    snap = build_snapshot(target_dir)
                    eps = [
                        (str(e["id"]), str(e["text"]), float(e["created_at"]))
                        for e in snap.get("episodes", [])  # type: ignore[attr-defined]
                        if isinstance(e, dict)
                    ]
                    count = asyncio.run(core.run_dream_cycle(eps[-20:]))
                    facts = core.memory.active_facts()
                self._send_json({"extracted_facts": count, "active_facts": facts})
                return

            if self.path == "/api/sim-day":
                with core_lock:
                    sim_state["day"] = int(sim_state["day"]) + 1
                    day_num = int(sim_state["day"])
                    t_morning = float(sim_state["virtual_now"]) + 9 * 3600.0
                    t_evening = t_morning + 7 * 3600.0
                    t_sleep = t_morning + 15 * 3600.0
                    sim_state["virtual_now"] = float(sim_state["virtual_now"]) + 24 * 3600.0

                    day_events = [
                        PerceivedInput(
                            episode_id=f"vday-{day_num}-am",
                            text=f"Віртуальний день {day_num}: перевіряю логи й працюю в коді.",
                            person=True,
                            addressed=False,
                            user_focused=True,
                            created_at=t_morning,
                        ),
                        PerceivedInput(
                            episode_id=f"vday-{day_num}-pm",
                            text=f"Віртуальний день {day_num}: треба перевірити стан бекапів.",
                            person=True,
                            addressed=False,
                            user_focused=True,
                            created_at=t_evening,
                        ),
                    ]
                    for ev in day_events:
                        asyncio.run(core.handle_perceived(ev, fast_cost_usd=0.0002))

                    dream_eps = [(ev.episode_id, ev.text, float(ev.created_at or 0.0)) for ev in day_events]
                    facts_upserted = asyncio.run(core.run_dream_cycle(dream_eps, slow_cost_usd=0.002))
                    core.attention.verbalize(now=t_sleep)
                    core.capsule.append_chronicle(
                        "sim_day",
                        {
                            "day": day_num,
                            "episodes_added": len(day_events),
                            "facts_upserted": facts_upserted,
                        },
                    )
                    facts = core.memory.active_facts()
                self._send_json(
                    {
                        "day": day_num,
                        "episodes_added": len(day_events),
                        "facts_upserted": facts_upserted,
                        "active_facts": facts,
                    }
                )
                return

            self.send_response(HTTPStatus.NOT_FOUND)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    return MicroscopeServer((host, port), Handler, core=core)
