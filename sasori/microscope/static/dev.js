const I18N = {
  en: {
    title: "Sasori Dev Sandbox",
    subtitle: "Autonomous Code, Pytest & Puppet Self-Improvement",
    nav_arena: "Arena",
    nav_lab: "Lab",
    nav_world: "Mini-World",
    nav_dev: "Dev Sandbox",
    main_goal: "SANDBOX OBJECTIVE",
    no_goal: "(No external goal — Free Life)",
    cfg_scenario: "Scenario",
    btn_transfer: "🧠 Import Universal Playbook from Mini-World",
    btn_auto: "▶ Run Autonomous",
    btn_pause: "⏸ Pause",
    btn_step: "+1 Step",
    btn_reset: "↺ Reset",
    files_title: "Workspace Files",
    pytest_title: "Pytest Output",
    puppets_title: "Synthesized Puppets (Agent Self-Created Tools)",
    playbook_title: "Transferred & Learned Playbook",
    log_title: "Autonomous Trace (Thought → Tool → Result)",
  },
  uk: {
    title: "Sasori Dev-Пісочниця",
    subtitle: "Автономний код, Pytest і самосинтез інструментів (Puppets)",
    nav_arena: "Арена",
    nav_lab: "Лабораторія",
    nav_world: "Міні-Світ",
    nav_dev: "Dev-Пісочниця",
    main_goal: "ЦІЛЬ У ПІСОЧНИЦІ",
    no_goal: "(Без зовнішньої мети — Вільне життя)",
    cfg_scenario: "Сценарій",
    btn_transfer: "🧠 Імпортувати Universal Playbook з Міні-Світу",
    btn_auto: "▶ Запустити автономно",
    btn_pause: "⏸ Пауза",
    btn_step: "+1 Крок",
    btn_reset: "↺ Скинути",
    files_title: "Файли у воркспейсі",
    pytest_title: "Вивід Pytest",
    puppets_title: "Створені агентом інструменти (Puppets)",
    playbook_title: "Перенесений і вивчений Playbook",
    log_title: "Автономний лог (Думка → Інструмент → Результат)",
  },
};

let lang = localStorage.getItem("sasori_ui_lang") || "uk";
let autoTimer = null;
let stepping = false;
let latest = null;

function setLang(next) {
  lang = next;
  localStorage.setItem("sasori_ui_lang", next);
  document.getElementById("lang-en").classList.toggle("active", lang === "en");
  document.getElementById("lang-uk").classList.toggle("active", lang === "uk");
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const key = el.getAttribute("data-i18n");
    if (I18N[lang][key]) el.textContent = I18N[lang][key];
  });
  if (latest) render(latest);
}

async function api(path, method = "GET", body = null) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body) opts.body = JSON.stringify(body);
  const res = await fetch(path, opts);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return await res.json();
}

function render(state) {
  latest = state;
  const baseGoal = state.main_goal || I18N[lang].no_goal;
  const selfPart = state.self_goal ? ` · 🎯 ${state.self_goal}` : "";
  document.getElementById("main-goal-text").textContent =
    state.tests_passed && state.main_goal ? "✅ " + baseGoal : baseGoal + selfPart;
  document.getElementById("tick-badge").textContent = `Tick ${state.tick}/${state.max_ticks}`;
  const tb = document.getElementById("test-badge");
  tb.textContent = state.tests_passed ? "✅ pytest PASS" : "❌ pytest FAIL";
  tb.classList.toggle("live", !!state.tests_passed);

  const llm = document.getElementById("llm-badge");
  llm.textContent = state.llm_enabled ? "OpenRouter" : "Offline Policy";
  llm.classList.toggle("live", !!state.llm_enabled);

  const sel = document.getElementById("cfg-scenario");
  if (sel.options.length === 0 && state.scenarios) {
    state.scenarios.forEach((s) => {
      const opt = document.createElement("option");
      opt.value = s.id;
      opt.textContent = lang === "uk" ? s.title_uk : s.title_en;
      sel.appendChild(opt);
    });
  }
  sel.value = state.scenario_id;

  const filesEl = document.getElementById("files-view");
  filesEl.innerHTML = "";
  Object.entries(state.files || {}).forEach(([name, code]) => {
    const box = document.createElement("div");
    box.style.cssText = "background:#0f1623;border:1px solid var(--border);border-radius:6px;padding:8px;";
    box.innerHTML = `<div style="font-size:11px;font-weight:700;color:var(--accent);margin-bottom:4px;">${name}</div>`;
    const pre = document.createElement("pre");
    pre.style.cssText = "margin:0;font-size:11px;white-space:pre-wrap;color:var(--text);";
    pre.textContent = code;
    box.appendChild(pre);
    filesEl.appendChild(box);
  });

  document.getElementById("pytest-out").textContent = state.last_test_output || "";
  document.getElementById("cfg-ver").textContent = `v${state.self_config?.version ?? 1}`;

  const pupEl = document.getElementById("puppets-list");
  pupEl.innerHTML = "";
  if ((state.puppets || []).length === 0) {
    pupEl.innerHTML = `<span class="ep-pill">None yet</span>`;
  } else {
    state.puppets.forEach((p) => {
      const sp = document.createElement("span");
      sp.className = "ep-pill won";
      sp.textContent = p;
      pupEl.appendChild(sp);
    });
  }

  const pbEl = document.getElementById("playbook-list");
  pbEl.innerHTML = "";
  (state.playbook || []).forEach((r) => {
    const d = document.createElement("div");
    d.className = "rule-item";
    d.innerHTML = `<span class="rule-scope">[${r.scope} · ${Math.round(r.confidence * 100)}%]</span>${r.rule}`;
    pbEl.appendChild(d);
  });

  const logEl = document.getElementById("action-log");
  logEl.innerHTML = "";
  (state.history || []).slice().reverse().forEach((h) => {
    const entry = document.createElement("div");
    entry.className = "log-entry";
    entry.innerHTML = `
      <div class="log-top">
        <span>[T${h.tick}] ${h.action}${h.arg ? "(" + h.arg.slice(0, 40) + ")" : ""}</span>
        <span>${h.mode || ""}</span>
      </div>
      <div class="log-thought">${h.thought || ""}</div>
      <div class="log-res ${h.ok ? "ok" : "fail"}">${(h.result || "").slice(0, 180)}</div>
    `;
    logEl.appendChild(entry);
  });

  if (state.done && autoTimer) stopAuto();
}

async function refresh() {
  render(await api("/api/dev/state"));
}

async function stepOnce() {
  if (stepping) return;
  stepping = true;
  try {
    render(await api("/api/dev/step", "POST", {}));
  } finally {
    stepping = false;
  }
}

function startAuto() {
  if (autoTimer) return;
  document.getElementById("btn-auto").disabled = true;
  document.getElementById("btn-pause").disabled = false;
  autoTimer = setInterval(() => {
    if (latest && latest.done) {
      stopAuto();
      return;
    }
    stepOnce();
  }, 650);
}

function stopAuto() {
  if (autoTimer) {
    clearInterval(autoTimer);
    autoTimer = null;
  }
  document.getElementById("btn-auto").disabled = false;
  document.getElementById("btn-pause").disabled = true;
}

document.getElementById("lang-en").addEventListener("click", () => setLang("en"));
document.getElementById("lang-uk").addEventListener("click", () => setLang("uk"));
document.getElementById("btn-auto").addEventListener("click", startAuto);
document.getElementById("btn-pause").addEventListener("click", stopAuto);
document.getElementById("btn-step").addEventListener("click", stepOnce);
document.getElementById("btn-reset").addEventListener("click", async () => {
  stopAuto();
  render(await api("/api/dev/reset", "POST", { scenario_id: document.getElementById("cfg-scenario").value }));
});
document.getElementById("cfg-scenario").addEventListener("change", async () => {
  stopAuto();
  render(await api("/api/dev/reset", "POST", { scenario_id: document.getElementById("cfg-scenario").value }));
});
document.getElementById("btn-transfer").addEventListener("click", async () => {
  render(await api("/api/dev/transfer", "POST", {}));
});

setLang(lang);
refresh();
