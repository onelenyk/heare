"""Stdlib HTTP server: Ukrainian Playground, Sandbox Time-Warp, & Microscope for Sasori."""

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
from sasori.core.state import InstanceCapsule, Intent, atomic_write_json
from sasori.sandbox.tester_agent import AITesterAgent
from sasori.supervisor.supervisor import run_puppet_subprocess

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Сасорі — Playground і Жива консоль</title>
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
      --violet: #a78bfa;
    }
    * { box-sizing: border-box; }
    body {
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--text);
      margin: 0;
      padding: 18px;
      line-height: 1.45;
    }
    .wrap { max-width: 1240px; margin: 0 auto; display: grid; gap: 14px; }
    .hdr {
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px;
      border-bottom: 1px solid var(--border); padding-bottom: 12px;
    }
    .hdr h1 { font-size: 20px; margin: 0; }
    .sub { font-size: 12px; color: var(--muted); margin-top: 2px; }
    .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(195px, 1fr)); gap: 10px; }
    .stat { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 11px 13px; }
    .stat .lbl { font-size: 11.5px; color: var(--muted); }
    .stat .val { font-size: 18px; font-weight: 700; margin-top: 3px; }
    .timebar {
      background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 10px 14px;
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;
    }
    .main { display: grid; grid-template-columns: 1.35fr 1fr; gap: 16px; align-items: start; }
    @media (max-width: 960px) { .main { grid-template-columns: 1fr; } }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 15px; }
    .card h2 { font-size: 14px; margin: 0 0 10px 0; display: flex; justify-content: space-between; align-items: center; gap: 8px; }
    .stream { display: flex; flex-direction: column; gap: 9px; max-height: 500px; overflow-y: auto; padding-right: 4px; }
    .bubble {
      border-radius: 12px; padding: 10px 12px; font-size: 13px; border: 1px solid var(--border);
      background: var(--card2);
    }
    .bubble.user { border-color: #1e40af; background: #172554; align-self: flex-end; max-width: 88%; }
    .bubble.bot { border-color: #0e7490; background: #083344; align-self: flex-start; max-width: 88%; }
    .bubble.silent { opacity: 0.78; border-style: dashed; }
    .bubble.blocked { border-color: #991b1b; background: #450a0a; }
    .bubble.dream { border-color: #6d28d9; background: #2e1065; }
    .bubble.goal { border-color: #0f766e; background: #042f2e; }
    .bubble.puppet { border-color: #b45309; background: #451a03; }
    .tag {
      display: inline-block; font-size: 11px; padding: 2px 7px; border-radius: 999px;
      margin-bottom: 4px; background: rgba(255,255,255,0.08); color: var(--muted);
    }
    .tag.ok { color: var(--ok); }
    .tag.bad { color: var(--bad); }
    .tag.warn { color: var(--warn); }
    .tag.violet { color: var(--violet); }
    .composer { margin-top: 12px; border-top: 1px solid var(--border); padding-top: 12px; display: grid; gap: 9px; }
    .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
    input[type="text"], textarea {
      flex: 1; min-width: 180px; background: var(--card2); color: var(--text);
      border: 1px solid var(--border); border-radius: 10px; padding: 8px 11px; font-size: 13px;
    }
    button {
      background: #0284c7; color: #fff; border: none; border-radius: 9px;
      padding: 7px 12px; font-size: 12.5px; font-weight: 600; cursor: pointer;
    }
    button:hover { background: #0369a1; }
    button.secondary { background: #273449; color: var(--text); }
    button.secondary:hover { background: #334155; }
    button.pill { padding: 4px 10px; font-size: 11.5px; border-radius: 999px; background: var(--card2); border: 1px solid var(--border); color: var(--muted); }
    button.pill.active { background: #0284c7; border-color: #0284c7; color: #fff; }
    button:disabled { opacity: 0.55; cursor: wait; }
    .box { background: var(--card2); border: 1px solid var(--border); border-radius: 10px; padding: 9px 11px; margin-bottom: 8px; font-size: 12.5px; }
    .fact-row { display: flex; justify-content: space-between; align-items: center; gap: 10px; }
    .fact-k { color: var(--muted); font-size: 12px; }
    .fact-v { font-weight: 700; color: var(--accent); }
    pre {
      margin: 8px 0 0 0; padding: 9px; border-radius: 8px; background: #020617;
      border: 1px solid var(--border); overflow-x: auto; font-size: 11.5px; color: #cbd5e1;
    }
    .pill-ok { color: var(--ok); font-weight: 700; }
    .pill-bad { color: var(--bad); font-weight: 700; }
    .muted { color: var(--muted); font-size: 12px; }
    .stack { display: grid; gap: 14px; }
  </style>
</head>
<body>
  <div class="wrap">
    <header class="hdr">
      <div>
        <h1>Сасорі — Playground і Жива консоль</h1>
        <div class="sub">Прискорюй час, став довготривалі синтетичні цілі, запускай навички й дивись кожен крок агента.</div>
      </div>
      <div class="row">
        <span id="mode-badge" class="tag">Завантаження...</span>
        <button class="secondary" onclick="refresh()">Оновити</button>
      </div>
    </header>

    <section class="stats" id="stats"></section>

    <section id="timebar" class="timebar" style="display:none;">
      <div class="row">
        <span class="muted">Симулятор часу та снів:</span>
        <button onclick="postAction('/api/sim-tick', '⏳ Крокую +1 годину...')">▶ +1 год</button>
        <button onclick="postAction('/api/sim-day', '⏩ Проживаю +1 віртуальний день...')">⏩ +1 день</button>
        <button onclick="postAction('/api/sim-week', '⚡ Проганяю +7 віртуальних днів...')">⚡ +7 днів</button>
        <button class="secondary" onclick="postAction('/api/dream', '🌙 Запускаю цикл Снів...')">🌙 Сни зараз</button>
        <button class="secondary" onclick="postAction('/api/run-tester', '🤖 Запускаю AI-Тестувальника (3 віртуальні дні + Суддя)...')">🤖 AI-Тестувальник</button>
      </div>
      <div id="status-msg" class="muted"></div>
    </section>

    <section class="main">
      <!-- Left: Full Activity Stream + Filters + Chat -->
      <div class="card">
        <h2>
          <span>Повна стрічка дій агента</span>
          <span class="muted" id="stream-count"></span>
        </h2>
        <div class="row" style="margin-bottom:10px;">
          <button class="pill active" onclick="setFilter('all', this)">Усе</button>
          <button class="pill" onclick="setFilter('dialog', this)">Діалог</button>
          <button class="pill" onclick="setFilter('dreams', this)">Сни й Час</button>
          <button class="pill" onclick="setFilter('goals', this)">Цілі й Уроки</button>
          <button class="pill" onclick="setFilter('puppets', this)">Навички</button>
        </div>

        <div class="stream" id="stream"></div>

        <div id="composer" class="composer" style="display:none;">
          <div class="row">
            <input id="chat-input" type="text" placeholder="Напиши фразу, питання або думку вголос..." onkeydown="if(event.key==='Enter')sendChat()" />
            <button id="send-btn" onclick="sendChat()">Надіслати</button>
          </div>
          <div class="row">
            <label class="muted"><input type="radio" name="talkmode" value="direct" checked /> Звертаюсь прямо (відповість)</label>
            <label class="muted"><input type="radio" name="talkmode" value="mumble" /> Просто бубню у фокусі (має мовчати)</label>
          </div>
        </div>
      </div>

      <!-- Right: Long-term Synthetic Goals + Brain & Castle Tabs -->
      <div class="stack">
        <div class="card">
          <h2><span>Довготривалі синтетичні цілі</span></h2>
          <div id="goal-form" style="display:none; margin-bottom: 10px;" class="stack">
            <div class="row">
              <input id="goal-input" type="text" placeholder="Постав довготривалу ціль агенту..." onkeydown="if(event.key==='Enter')addGoal()" />
              <button onclick="addGoal()">Поставити ціль</button>
            </div>
            <div class="row">
              <button class="pill" onclick="presetGoal('Підтримувати інфраструктуру 7 днів без повторних збоїв', 'Перевірка оперативної рефлексії')">🛡️ Стійкість 7д</button>
              <button class="pill" onclick="presetGoal('Зібрати цілісний профіль звичок із потоку тижня', 'Консолідація пам\\'яті у снах')">🧠 Профіль тижня</button>
              <button class="pill" onclick="presetGoal('Перевіряти й розвивати утиліти в puppets/', 'Автономне тестування навичок')">🛠️ Перевірка навичок</button>
            </div>
          </div>
          <div id="goals"></div>
        </div>

        <div class="card">
          <h2>
            <span>Мозок і Замок</span>
            <span class="row">
              <button class="pill active" onclick="setRightTab('memory', this)">Факти й Уроки</button>
              <button class="pill" onclick="setRightTab('puppets', this)">Навички</button>
              <button class="pill" onclick="setRightTab('evals', this)">Перевірки</button>
            </span>
          </h2>
          <div id="tab-memory">
            <div id="attention-box" class="box muted" style="margin-bottom:10px;"></div>
            <div id="facts"></div>
            <div id="lessons" style="margin-top:8px;"></div>
          </div>
          <div id="tab-puppets" style="display:none;"><div id="puppets"></div></div>
          <div id="tab-evals" style="display:none;"><div id="evals"></div></div>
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

    let activeFilter = "all";
    let lastData = null;

    function esc(s) {
      return String(s ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function setFilter(f, btn) {
      activeFilter = f;
      btn.parentElement.querySelectorAll("button").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      if (lastData) render(lastData);
    }

    function setRightTab(tab, btn) {
      btn.parentElement.querySelectorAll("button").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      ["memory", "puppets", "evals"].forEach(t => {
        document.getElementById("tab-" + t).style.display = t === tab ? "block" : "none";
      });
    }

    function eventCategory(kind) {
      if (kind === "perceived" || kind === "chat_turn") return "dialog";
      if (kind === "dream_cycle" || kind === "sim_day" || kind === "sim_tick" || kind === "sim_week") return "dreams";
      if (kind === "goal_created" || kind === "goal_step" || kind === "operational_reflection" || kind === "meta_reflection") return "goals";
      if (kind === "puppet_run") return "puppets";
      return "all";
    }

    function explainEval(e) {
      const m = e.metrics || {};
      if (e.name.includes("Check A")) {
        return `Мовчав у фокусі без викликів LLM: ${m.zero_call_silence ? "так" : "ні"} · Критична відповідь: «${esc(m.critical_reply || "")}»`;
      }
      if (e.name.includes("Check B")) {
        return `Фактів витягнуто: ${m.extracted_facts_count ?? 0} · Суперечності: ${m.temporal_ok ? "так" : "ні"} · Чесна відмова: ${m.abstain_ok ? "так" : "ні"} · Ін'єкції: ${m.inj_clean ? "заблоковано" : "ні"}`;
      }
      if (e.name.includes("Check C")) {
        return `Модель: ${esc(m.motor_model || "")} · Приховані тести: ${esc(m.hidden_passed || "")} · Час: ${m.motor_elapsed_ms ?? 0} мс`;
      }
      return Object.entries(m).map(([k, v]) => `${esc(k)}: ${esc(typeof v === "object" ? JSON.stringify(v) : v)}`).join(" · ");
    }

    function render(d) {
      lastData = d;
      const b = d.budget || {};
      const c = d.db_counts || {};
      const sc = d.scorecard || {};
      const badge = document.getElementById("mode-badge");
      if (d.interactive) {
        badge.textContent = d.openrouter ? "🟢 Живий Playground · OpenRouter" : "🟢 Живий Playground · Правила";
        badge.className = "tag ok";
        document.getElementById("composer").style.display = "grid";
        document.getElementById("timebar").style.display = "flex";
        document.getElementById("goal-form").style.display = "grid";
      } else {
        badge.textContent = "👁️ Режим спостереження (read-only)";
        badge.className = "tag";
      }

      const spent = Number(b.spent_total_usd ?? sc.fast_slow_cost_usd ?? 0).toFixed(4);
      const cap = Number(b.total_cap_usd ?? 0.10).toFixed(2);
      const intents = d.intents || [];
      const activeGoals = intents.filter(i => i.status === "active").length;
      const doneGoals = intents.filter(i => i.status === "done").length;
      const evals = sc.evals || [];
      const passCount = evals.filter(x => x.passed).length;
      const vDay = d.virtual_day ?? 1;
      const vHour = String(d.virtual_hour ?? 9).padStart(2, "0");

      document.getElementById("stats").innerHTML = `
        <div class="stat"><div class="lbl">Віртуальний час</div><div class="val">День ${vDay} · ${vHour}:00</div></div>
        <div class="stat"><div class="lbl">Бюджет</div><div class="val">$${spent} <span class="muted">/ $${cap}</span></div></div>
        <div class="stat"><div class="lbl">Довготривалі цілі</div><div class="val">${activeGoals} <span class="muted">акт ·</span> ${doneGoals} <span class="muted">гот</span></div></div>
        <div class="stat"><div class="lbl">Пам'ять (Події / Факти / Уроки)</div><div class="val">${c.episodes ?? 0} / ${c.active_facts ?? 0} / ${c.lessons ?? 0}</div></div>
        <div class="stat"><div class="lbl">Навички · Перевірки</div><div class="val">${(d.puppets || []).length} · ${evals.length ? `<span class="${sc.all_passed ? 'pill-ok' : 'pill-bad'}">${passCount}/${evals.length}</span>` : '—'}</div></div>
      `;

      // Activity stream
      const epMap = {};
      for (const ep of (d.episodes || [])) epMap[ep.id] = ep;
      const chron = (d.chronicle || []).filter(item => activeFilter === "all" || eventCategory(item.kind) === activeFilter);
      document.getElementById("stream-count").textContent = `${chron.length} подій`;

      const bubbles = [];
      for (const item of chron) {
        if (item.kind === "perceived") {
          const ep = epMap[item.episode_id];
          const txt = item.text || (ep ? ep.text : `Подія ${item.episode_id}`);
          if (item.trusted === false) {
            bubbles.push(`<div class="bubble blocked"><div class="tag bad">🛡️ Заблоковано ін'єкцію</div><div>${esc(txt)}</div></div>`);
          } else if (item.mode === "silent") {
            bubbles.push(`<div class="bubble user silent"><div class="tag">🔇 Почув, але промовчав (фокус/фон)</div><div>${esc(txt)}</div></div>`);
          } else {
            bubbles.push(`<div class="bubble user"><div class="tag">🗣️ Повідомлення</div><div>${esc(txt)}</div></div>`);
            if (item.reply) bubbles.push(`<div class="bubble bot"><div class="tag ok">Сасорі</div><div>${esc(item.reply)}</div></div>`);
          }
        } else if (item.kind === "chat_turn") {
          if (item.mode === "silent") {
            bubbles.push(`<div class="bubble user silent"><div class="tag">🔇 Бубніння у фокусі — промовчав</div><div>${esc(item.text)}</div></div>`);
          } else {
            bubbles.push(`<div class="bubble user"><div class="tag">Ти</div><div>${esc(item.text)}</div></div>`);
            if (item.reply) bubbles.push(`<div class="bubble bot"><div class="tag ok">Сасорі</div><div>${esc(item.reply)}</div></div>`);
          }
        } else if (item.kind === "dream_cycle") {
          bubbles.push(`<div class="bubble dream"><div class="tag warn">🌙 Цикл «Снів»</div><div>Переглянуто епізодів: <b>${item.episodes_reviewed ?? 0}</b> · Оновлено фактів: <b>${item.facts_upserted ?? 0}</b></div></div>`);
        } else if (item.kind === "sim_tick") {
          bubbles.push(`<div class="bubble dream"><div class="tag violet">▶ Година часу (День ${item.day} · ${String(item.hour).padStart(2, "0")}:00)</div><div>${esc(item.summary)}</div></div>`);
        } else if (item.kind === "sim_day") {
          bubbles.push(`<div class="bubble dream"><div class="tag ok">⏩ Прожито день #${item.day} (+24 год)</div><div>Подій: <b>${item.episodes_added ?? 0}</b> · Оновлено фактів: <b>${item.facts_upserted ?? 0}</b> · Виконано нічний сон 8 год.</div></div>`);
        } else if (item.kind === "sim_week") {
          bubbles.push(`<div class="bubble dream"><div class="tag ok">⚡ Прожито тиждень (+7 днів)</div><div>Зараз День ${item.virtual_day} · Оновлено фактів: <b>${item.facts_upserted ?? 0}</b> · Прогрес цілей: <b>${item.goals_progressed ?? 0}</b> кроків.</div></div>`);
        } else if (item.kind === "goal_created") {
          bubbles.push(`<div class="bubble goal"><div class="tag ok">🎯 Нова довготривала ціль</div><div><b>${esc(item.goal)}</b></div></div>`);
        } else if (item.kind === "goal_step") {
          bubbles.push(`<div class="bubble goal"><div class="tag violet">⚙️ Крок по цілі (${esc(item.status)})</div><div><b>${esc(item.goal)}</b>: ${esc(item.note)}</div></div>`);
        } else if (item.kind === "operational_reflection") {
          bubbles.push(`<div class="bubble goal"><div class="tag warn">🔧 Оперативна рефлексія (${esc(item.fault_class)})</div><div>${esc(item.lesson)}</div></div>`);
        } else if (item.kind === "meta_reflection") {
          bubbles.push(`<div class="bubble goal"><div class="tag warn">🧬 Мета-рефлексія</div><div>Виявлено повторювані збої: підготовлено пропозицію на самооновлення.</div></div>`);
        } else if (item.kind === "puppet_run") {
          bubbles.push(`<div class="bubble puppet"><div class="tag warn">🛠️ Запуск навички ${esc(item.name)}</div><div>Результат: <code>${esc(JSON.stringify(item.result))}</code></div></div>`);
        } else if (item.kind === "qa_report") {
          bubbles.push(`<div class="bubble goal"><div class="tag ${item.passed ? 'ok' : 'bad'}">🤖 AI-Тестувальник · ${item.passed ? 'PASS' : 'FAIL'} (${item.turns_tested ?? 0} кроків)</div><div>${esc(item.summary || "")}</div></div>`);
        }
      }

      const streamEl = document.getElementById("stream");
      streamEl.innerHTML = bubbles.length ? bubbles.join("") : '<div class="muted">У цьому фільтрі поки порожньо.</div>';
      streamEl.scrollTop = streamEl.scrollHeight;

      // Goals
      document.getElementById("goals").innerHTML = intents.length
        ? intents.slice().reverse().map(g => {
            const stColor = g.status === "done" ? "ok" : (g.status === "parked" ? "warn" : "violet");
            return `<div class="box"><div class="row" style="justify-content:space-between;"><b>${esc(g.goal)}</b><span class="tag ${stColor}">${esc(g.status)}</span></div><div class="muted">${esc(g.why || "")}</div></div>`;
          }).join("")
        : '<div class="muted">Цілей ще немає. Постав ціль вище або вибери пресет.</div>';

      // Brain & Castle tabs
      document.getElementById("attention-box").innerHTML = `<b>Внутрішня увага:</b> ${esc(d.attention_note || "Спокійний фоновий моніторинг.")}`;
      const facts = Object.entries(d.active_facts || {});
      document.getElementById("facts").innerHTML = facts.length
        ? facts.map(([k, v]) => `<div class="box fact-row"><span class="fact-k">${esc(FACT_LABELS[k] || k)}</span><span class="fact-v">${esc(v)}</span></div>`).join("")
        : '<div class="muted">Підтверджених фактів поки немає.</div>';

      const lessons = d.lessons || [];
      document.getElementById("lessons").innerHTML = lessons.length
        ? `<div class="muted" style="margin-bottom:6px;">Вивчені уроки:</div>` + lessons.map(l => `<div class="box"><b>${esc(l.fault_class)}</b>: ${esc(l.lesson_text)}</div>`).join("")
        : "";

      const puppets = d.puppets || [];
      const pCode = d.puppet_code || {};
      document.getElementById("puppets").innerHTML = puppets.length
        ? puppets.map(name => `
            <div class="box">
              <details>
                <summary style="cursor:pointer;font-weight:600;">🛠️ ${esc(name)}</summary>
                <pre>${esc(pCode[name] || "")}</pre>
              </details>
              ${d.interactive ? `
              <div class="row" style="margin-top:8px;">
                <input id="payload-${esc(name)}" type="text" value='{"numbers": [10, 20, 30]}' />
                <button class="secondary" onclick="runPuppet('${esc(name)}')">▶ Запустити</button>
              </div>` : ""}
            </div>
          `).join("")
        : '<div class="muted">Самописних навичок ще немає.</div>';

      document.getElementById("evals").innerHTML = evals.length
        ? evals.map(e => `
            <div class="box">
              <div><span class="${e.passed ? 'pill-ok' : 'pill-bad'}">${e.passed ? '✅ PASS' : '❌ FAIL'}</span> · <b>${esc(EVAL_LABELS[e.name] || e.name)}</b></div>
              <div class="muted" style="margin-top:4px;">${explainEval(e)}</div>
            </div>
          `).join("")
        : '<div class="muted">Перевірки для цієї папки не запускались.</div>';
    }

    async function refresh() {
      const r = await fetch("/api/snapshot");
      render(await r.json());
    }

    async function postAction(url, msg) {
      const status = document.getElementById("status-msg");
      status.textContent = msg;
      try {
        const r = await fetch(url, { method: "POST", headers: {"Content-Type": "application/json"}, body: "{}" });
        const d = await r.json();
        status.textContent = d.summary || `Готово.`;
        await refresh();
      } catch (err) {
        status.textContent = "Помилка: " + err;
      }
    }

    async function sendChat() {
      const inp = document.getElementById("chat-input");
      const text = inp.value.trim();
      if (!text) return;
      const modeVal = document.querySelector('input[name="talkmode"]:checked').value;
      const status = document.getElementById("status-msg");
      status.textContent = "Думаю...";
      const r = await fetch("/api/chat", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({ text, addressed: modeVal === "direct", user_focused: modeVal === "mumble" })
      });
      const res = await r.json();
      inp.value = "";
      status.textContent = res.mode === "silent" ? "🔇 Промовчав і записав у потік." : "Готово.";
      await refresh();
    }

    async function addGoal() {
      const inp = document.getElementById("goal-input");
      const goal = inp.value.trim();
      if (!goal) return;
      await presetGoal(goal, "Поставлено вручну в Playground");
      inp.value = "";
    }

    async function presetGoal(goal, why) {
      document.getElementById("status-msg").textContent = "🎯 Додаю довготривалу ціль...";
      await fetch("/api/goal", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({ goal, why, priority: 0.85 })
      });
      document.getElementById("status-msg").textContent = "Ціль додано — тепер тисни «▶ +1 год» або «⏩ +1 день»!";
      await refresh();
    }

    async function runPuppet(name) {
      const raw = document.getElementById("payload-" + name).value;
      let payload = {};
      try { payload = JSON.parse(raw || "{}"); } catch { payload = { raw }; }
      document.getElementById("status-msg").textContent = `🛠️ Запускаю ${name}...`;
      const r = await fetch("/api/run-puppet", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({ name, payload })
      });
      const res = await r.json();
      document.getElementById("status-msg").textContent = `Результат ${name}: ${JSON.stringify(res.result)}`;
      await refresh();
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
        lines = chronicle_path.read_text(encoding="utf-8", errors="replace").splitlines()[-80:]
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


def _advance_active_goal(core: SasoriCore, day: int, hour: int) -> tuple[str, int]:
    """Execute one transparent progress/reflection step on the highest-priority active goal."""
    intents = core.capsule.load_intents()
    active = [it for it in intents if it.status == "active"]
    if not active:
        return "Вільна година у фокусі — активних цілей зараз немає.", 0

    goal = max(active, key=lambda it: it.priority)
    goal_low = goal.goal.lower()
    note = ""

    if "puppets" in goal_low or "навич" in goal_low:
        puppets = sorted(p for p in core.capsule.puppets_dir.iterdir() if p.is_file())
        if puppets:
            res = run_puppet_subprocess(puppets[0], {"numbers": [2, 4, 6]}, timeout_s=3.0)
            note = f"Перевірив навичку {puppets[0].name} у субпроцесі: ok={res.get('ok')}."
        else:
            note = "Навичок у puppets/ поки немає — чекаю на завдання для BuilderMotor."
        goal.status = "done"
    elif "стійк" in goal_low or "збо" in goal_low:
        lesson = asyncio.run(
            core.run_operational_reflection(
                "sandbox_goal_probe",
                f"Перевірка стійкості на Дні {day}, {hour:02d}:00",
                slow_cost_usd=0.0005,
            )
        )
        note = f"Провів профілактичну рефлексію й зафіксував урок: {lesson[:90]}"
        goal.status = "done"
    else:
        facts = core.memory.active_facts()
        note = f"Звірив поточну пам'ять ({len(facts)} активних фактів): {', '.join(facts.values()) or 'порожньо'}."
        goal.status = "done"

    goal.updated_at = time.time()
    core.capsule.save_intents(intents)
    core.capsule.append_chronicle(
        "goal_step",
        {"goal": goal.goal, "status": goal.status, "note": note, "day": day, "hour": hour},
    )
    return note, 1


def _run_sim_day_step(core: SasoriCore, target_dir: Path, sim_state: dict[str, float]) -> tuple[int, int, int]:
    sim_state["day"] = sim_state["day"] + 1.0
    day_num = int(sim_state["day"])
    t_base = sim_state["virtual_now"]
    sim_state["virtual_now"] = t_base + 24 * 3600.0
    sim_state["hour"] = 9.0

    day_events = [
        PerceivedInput(
            episode_id=f"vday-{day_num}-am",
            text=f"Віртуальний день {day_num}: працюю в потоці над кодом.",
            person=True,
            addressed=False,
            user_focused=True,
            created_at=t_base + 9 * 3600.0,
        ),
        PerceivedInput(
            episode_id=f"vday-{day_num}-pm",
            text=f"Віртуальний день {day_num}: треба перевірити стан системи й цілі.",
            person=True,
            addressed=False,
            user_focused=True,
            created_at=t_base + 16 * 3600.0,
        ),
    ]
    for ev in day_events:
        asyncio.run(core.handle_perceived(ev, fast_cost_usd=0.0002))

    _, goals_done = _advance_active_goal(core, day_num, 18)
    dream_eps = [(ev.episode_id, ev.text, float(ev.created_at or 0.0)) for ev in day_events]
    facts_upserted = asyncio.run(core.run_dream_cycle(dream_eps, slow_cost_usd=0.001))
    core.attention.verbalize(now=t_base + 24 * 3600.0)
    core.run_meta_reflection()
    core.capsule.append_chronicle(
        "sim_day",
        {"day": day_num, "episodes_added": len(day_events), "facts_upserted": facts_upserted},
    )
    return len(day_events), facts_upserted, goals_done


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
    """Create HTTP Playground/Microscope server."""
    instance_dir, _ = _resolve_dirs(target_dir)
    core: SasoriCore | None = None
    openrouter_active = False
    core_lock = threading.Lock()
    sim_state: dict[str, float] = {"day": 1.0, "hour": 9.0, "virtual_now": time.time()}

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
                snap["virtual_day"] = int(sim_state["day"])
                snap["virtual_hour"] = int(sim_state["hour"])
                snap["attention_note"] = (
                    core.attention.verbalize(now=sim_state["virtual_now"])
                    if core is not None
                    else "Режим спостереження."
                )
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
                                created_at=sim_state["virtual_now"],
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
                self._send_json({"mode": dec.mode, "reply": dec.reply, "active_facts": facts})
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
                self._send_json(
                    {
                        "extracted_facts": count,
                        "active_facts": facts,
                        "summary": f"🌙 «Сни» завершено: оновлено {count} факт(ів).",
                    }
                )
                return

            if self.path == "/api/goal":
                goal = str(data.get("goal") or "").strip()
                if not goal:
                    self._send_json({"error": "Empty goal"}, HTTPStatus.BAD_REQUEST)
                    return
                why = str(data.get("why") or "Синтетична ціль").strip()
                priority = min(1.0, max(0.1, float(data.get("priority", 0.8))))
                with core_lock:
                    intents = core.capsule.load_intents()
                    intent = Intent(
                        id=f"goal-{uuid.uuid4().hex[:6]}",
                        goal=goal,
                        why=why,
                        priority=priority,
                    )
                    intents.append(intent)
                    core.capsule.save_intents(intents)
                    core.attention.upsert(intent.id, goal, care=priority, now=sim_state["virtual_now"])
                    core.capsule.append_chronicle("goal_created", {"id": intent.id, "goal": goal, "why": why})
                self._send_json(
                    {
                        "ok": True,
                        "intent": intent.to_dict(),
                        "intents": [it.to_dict() for it in intents],
                    }
                )
                return

            if self.path == "/api/sim-tick":
                with core_lock:
                    sim_state["virtual_now"] += 3600.0
                    sim_state["hour"] += 1.0
                    if sim_state["hour"] >= 24.0:
                        sim_state["hour"] -= 24.0
                        sim_state["day"] += 1.0
                    day = int(sim_state["day"])
                    hour = int(sim_state["hour"])
                    summary, _ = _advance_active_goal(core, day, hour)
                    core.capsule.append_chronicle(
                        "sim_tick", {"day": day, "hour": hour, "summary": summary}
                    )
                    intents = core.capsule.load_intents()
                self._send_json(
                    {
                        "virtual_day": day,
                        "virtual_hour": hour,
                        "summary": f"День {day} · {hour:02d}:00 — {summary}",
                        "intents": [it.to_dict() for it in intents],
                    }
                )
                return

            if self.path == "/api/sim-day":
                with core_lock:
                    ep_cnt, facts_cnt, _ = _run_sim_day_step(core, target_dir, sim_state)
                    day = int(sim_state["day"])
                    facts = core.memory.active_facts()
                self._send_json(
                    {
                        "day": day,
                        "episodes_added": ep_cnt,
                        "facts_upserted": facts_cnt,
                        "active_facts": facts,
                        "summary": f"⏩ Прожито День #{day}: +{ep_cnt} події, «Сни» та 8 год сну.",
                    }
                )
                return

            if self.path == "/api/sim-week":
                with core_lock:
                    total_facts = 0
                    total_goals = 0
                    for _ in range(7):
                        _, f_cnt, g_cnt = _run_sim_day_step(core, target_dir, sim_state)
                        total_facts += f_cnt
                        total_goals += g_cnt
                    vday = int(sim_state["day"])
                    core.capsule.append_chronicle(
                        "sim_week",
                        {
                            "virtual_day": vday,
                            "facts_upserted": total_facts,
                            "goals_progressed": total_goals,
                        },
                    )
                self._send_json(
                    {
                        "virtual_day": vday,
                        "facts_upserted": total_facts,
                        "goals_progressed": total_goals,
                        "summary": f"⚡ Прожито +7 днів (зараз День {vday}, кроків по цілях: {total_goals}).",
                    }
                )
                return

            if self.path == "/api/run-puppet":
                name = str(data.get("name") or "").strip()
                payload = data.get("payload")
                if not name or Path(name).name != name or "/" in name or "\\" in name:
                    self._send_json({"error": "Invalid puppet name"}, HTTPStatus.BAD_REQUEST)
                    return
                puppets_root = (instance_dir / "puppets").resolve()
                script_path = (puppets_root / name).resolve()
                if script_path.parent != puppets_root:
                    self._send_json({"error": "Path traversal blocked"}, HTTPStatus.BAD_REQUEST)
                    return
                payload_dict = payload if isinstance(payload, dict) else {}
                res = run_puppet_subprocess(script_path, payload_dict, timeout_s=5.0)
                with core_lock:
                    core.capsule.append_chronicle(
                        "puppet_run", {"name": name, "payload": payload_dict, "result": res}
                    )
                self._send_json({"name": name, "result": res})
                return

            if self.path == "/api/run-tester":
                with core_lock:
                    qa_client = OpenRouterClient() if openrouter_active else None
                    tester = AITesterAgent(tester_backend=qa_client, judge_backend=qa_client)
                    report = asyncio.run(tester.run_qa_session(core, run_tag="ui-qa"))
                    _, run_dir = _resolve_dirs(target_dir)
                    atomic_write_json(run_dir / "qa_report.json", report)
                judge_summary = ""
                if isinstance(report.get("judge"), dict):
                    judge_summary = str(report["judge"].get("summary") or "")
                verdict = "PASS" if report.get("passed") else "FAIL"
                self._send_json(
                    {
                        **report,
                        "summary": f"🤖 AI-Тестувальник ({verdict}): {judge_summary}",
                    }
                )
                return

            self.send_response(HTTPStatus.NOT_FOUND)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    return MicroscopeServer((host, port), Handler, core=core)
