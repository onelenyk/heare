const I18N = {
  en: {
    title: "Sasori Mini-World",
    subtitle: "Multiplayer Proactive & Self-Improving Sandbox",
    nav_arena: "Arena",
    nav_lab: "Lab",
    nav_world: "Mini-World",
    main_goal: "MAIN GOAL",
    cfg_mode: "Mode",
    cfg_agents: "Agents",
    cfg_view: "Vision",
    cfg_fog: "Fog of War",
    btn_auto: "▶ Start Session",
    btn_pause: "⏸ Pause",
    btn_step: "+1 Step",
    btn_train: "⚡ Auto-Train (3 Rounds)",
    btn_reset: "↺ Reset",
    sessions_title: "Background Sessions (Independent of Tab)",
    btn_new_session: "+ New Session",
    builder_title: "⚙️ World Goal & Agent Styles / Personal Goals",
    builder_main_goal: "Main Goal (empty = mode default)",
    btn_apply_builder: "Apply & Reset Session",
    inject_event: "World Events:",
    ev_storm: "⛈️ Storm (-20 energy)",
    ev_supply: "📦 Supply Crate",
    ev_replenish: "🌲 Replenish",
    agents_title: "Sasori Instances (Independent Cores)",
    chat_title: "Agent-to-Agent Comms & Trust",
    chat_ph: "Message agents (without stopping them)...",
    btn_send: "Send",
    playbook_title: "Self-Improvement & Playbook",
    log_title: "Autonomous Trace (Thought → Action → Result)",
    goal_done: "✅ Goal Achieved! Self-reflection saved to Playbook.",
  },
  uk: {
    title: "Sasori Міні-Світ",
    subtitle: "Мультиплеєрна проактивна пісочниця із самонавчанням",
    nav_arena: "Арена",
    nav_lab: "Лабораторія",
    nav_world: "Міні-Світ",
    main_goal: "ГОЛОВНА МЕТА",
    cfg_mode: "Режим",
    cfg_agents: "Агенти",
    cfg_view: "Огляд",
    cfg_fog: "Туман війни",
    btn_auto: "▶ Запустити сесію",
    btn_pause: "⏸ Пауза",
    btn_step: "+1 Крок",
    btn_train: "⚡ Авто-навчання (3 раунди)",
    btn_reset: "↺ Скинути",
    sessions_title: "Фонові сесії (працюють незалежно від сторінки)",
    btn_new_session: "+ Нова сесія",
    builder_title: "⚙️ Конструктор мети світу, стилів і цілей агентів",
    builder_main_goal: "Головна мета світу (порожньо = за замовчуванням режиму)",
    btn_apply_builder: "Застосувати до сесії",
    inject_event: "Події світу:",
    ev_storm: "⛈️ Шторм (-20 енергії)",
    ev_supply: "📦 Ящик ресурсів",
    ev_replenish: "🌲 Поповнити ресурси",
    agents_title: "Екземпляри Сасорі (незалежні ядра)",
    chat_title: "Комунікація агентів і довіра",
    chat_ph: "Написати агентам (без зупинки автономності)...",
    btn_send: "Надіслати",
    playbook_title: "Самопокращення і Playbook",
    log_title: "Автономний лог (Думка → Дія → Результат)",
    goal_done: "✅ Мету досягнуто! Уроки збережено в Playbook.",
  },
};

const NODE_ICONS = {
  site: "🏗️",
  camp: "⛺",
  forest: "🌲",
  quarry: "🪨",
  mine: "⛏️",
  water: "💧",
  ruins: "🏛️",
  tower: "🗼",
};

let lang = localStorage.getItem("sasori_ui_lang") || "uk";
let activeSessionId = localStorage.getItem("sasori_world_session_id") || "";
let pollTimer = null;
let stepping = false;
let latestState = null;

function setLang(next) {
  lang = next;
  localStorage.setItem("sasori_ui_lang", next);
  document.getElementById("lang-en").classList.toggle("active", lang === "en");
  document.getElementById("lang-uk").classList.toggle("active", lang === "uk");
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const key = el.getAttribute("data-i18n");
    if (I18N[lang][key]) el.textContent = I18N[lang][key];
  });
  document.querySelectorAll("[data-i18n-ph]").forEach((el) => {
    const key = el.getAttribute("data-i18n-ph");
    if (I18N[lang][key]) el.placeholder = I18N[lang][key];
  });
  if (latestState) renderState(latestState);
}

function currentViewAs() {
  return document.getElementById("cfg-view").value || "all";
}

async function api(path, method = "GET", body = null) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body) opts.body = JSON.stringify(body);
  const res = await fetch(path, opts);
  if (!res.ok) {
    throw new Error(`HTTP ${res.status}`);
  }
  return await res.json();
}

function renderGrid(state) {
  const grid = document.getElementById("grid-map");
  grid.innerHTML = "";
  const nodeMap = new Map();
  (state.nodes || []).forEach((n) => nodeMap.set(`${n.x},${n.y}`, n));

  const exploredSet = state.explored_cells
    ? new Set(state.explored_cells.map(([x, y]) => `${x},${y}`))
    : null;

  const exploredByAgent = new Map();
  Object.entries(state.explored_by_agent || {}).forEach(([aid, coords]) => {
    exploredByAgent.set(aid, new Set(coords.map(([x, y]) => `${x},${y}`)));
  });
  const agentColor = new Map((state.agents || []).map((a) => [a.agent_id, a.color]));

  const agentsByCell = new Map();
  (state.agents || []).forEach((ag) => {
    if (!ag.visible) return;
    const key = `${ag.x},${ag.y}`;
    if (!agentsByCell.has(key)) agentsByCell.set(key, []);
    agentsByCell.get(key).push(ag);
  });

  const hazardSet = new Set((state.hazards || []).map(([x, y]) => `${x},${y}`));
  const crateSet = new Set((state.crates || []).map(([x, y]) => `${x},${y}`));

  for (let y = 0; y < state.height; y++) {
    for (let x = 0; x < state.width; x++) {
      const cell = document.createElement("div");
      cell.className = "cell";
      const key = `${x},${y}`;
      const isFog = exploredSet && !exploredSet.has(key);
      if (isFog) {
        cell.classList.add("fog");
      } else {
        const explorers = [];
        exploredByAgent.forEach((set, aid) => {
          if (set.has(key)) explorers.push(aid);
        });
        if (!exploredSet && explorers.length === 0) {
          cell.classList.add("unexplored");
        }
        const node = nodeMap.get(key);
        if (node) {
          cell.classList.add(`zone-${node.kind}`);
          const icon = document.createElement("span");
          icon.textContent = NODE_ICONS[node.kind] || "•";
          cell.appendChild(icon);

          const lbl = document.createElement("span");
          lbl.className = "cell-label";
          lbl.textContent = node.owner ? node.owner[0] : node.kind;
          cell.appendChild(lbl);

          if (node.max_stock > 0) {
            const st = document.createElement("span");
            st.className = "cell-stock";
            st.textContent = node.stock;
            cell.appendChild(st);
          }
        } else if (hazardSet.has(key)) {
          const hz = document.createElement("span");
          hz.textContent = "⚠️";
          hz.title = "Hazard (-10 energy, -8 HP)";
          cell.appendChild(hz);
        } else if (crateSet.has(key)) {
          const cr = document.createElement("span");
          cr.textContent = "📦";
          cr.title = "Abandoned Supply Crate";
          cell.appendChild(cr);
        }
        if (!exploredSet && explorers.length > 0) {
          const marks = document.createElement("div");
          marks.className = "explored-marks";
          explorers.forEach((aid) => {
            const m = document.createElement("span");
            m.className = "exp-mark";
            m.style.background = agentColor.get(aid) || "#38bdf8";
            m.title = `Explored by ${aid}`;
            marks.appendChild(m);
          });
          cell.appendChild(marks);
        }
      }

      const hereAgents = agentsByCell.get(key);
      if (hereAgents && hereAgents.length > 0) {
        const dots = document.createElement("div");
        dots.className = "agent-dots";
        hereAgents.forEach((ag) => {
          const d = document.createElement("span");
          d.className = "agent-dot";
          d.style.background = ag.color;
          d.textContent = ag.agent_id[0];
          d.title = `${ag.agent_id} (${ag.persona})`;
          dots.appendChild(d);
        });
        cell.appendChild(dots);
      }

      grid.appendChild(cell);
    }
  }
}

function renderSessions(state) {
  const listEl = document.getElementById("sessions-list");
  if (!listEl) return;
  listEl.innerHTML = "";
  const sessions = state.sessions || [];
  sessions.forEach((s) => {
    const pill = document.createElement("div");
    pill.className = `sess-pill ${s.session_id === state.session_id ? "active" : ""}`;
    pill.innerHTML = `
      <span class="sess-dot ${s.status}"></span>
      <span>${s.name} · ${String(s.mode).toUpperCase()} · T${s.tick}/${s.max_ticks}</span>
    `;
    pill.addEventListener("click", async () => {
      activeSessionId = s.session_id;
      localStorage.setItem("sasori_world_session_id", activeSessionId);
      await refreshState();
    });
    if (sessions.length > 1) {
      const del = document.createElement("button");
      del.className = "sess-del";
      del.textContent = "✕";
      del.title = "Delete session";
      del.addEventListener("click", async (e) => {
        e.stopPropagation();
        const next = await api("/api/world/sessions/delete", "POST", { session_id: s.session_id });
        activeSessionId = next.session_id || "";
        localStorage.setItem("sasori_world_session_id", activeSessionId);
        renderState(next);
      });
      pill.appendChild(del);
    }
    listEl.appendChild(pill);
  });
}

function renderState(state) {
  latestState = state;
  if (state.session_id) {
    activeSessionId = state.session_id;
    localStorage.setItem("sasori_world_session_id", activeSessionId);
  }
  renderSessions(state);
  const isRunning = state.session_status === "running";
  document.getElementById("btn-auto").disabled = isRunning;
  document.getElementById("btn-pause").disabled = !isRunning;
  syncPolling(isRunning);
  document.getElementById("main-goal-text").textContent = state.goal_done
    ? I18N[lang].goal_done
    : state.main_goal;
  document.getElementById("mode-badge").textContent = String(state.mode || "coop").toUpperCase();
  document.getElementById("tick-badge").textContent = `Tick ${state.tick}/${state.max_ticks || 85}`;
  const phaseIcons = { day: "☀️ day", dusk: "🌆 dusk", night: "🌙 night" };
  document.getElementById("day-badge").textContent = phaseIcons[state.day_phase] || state.day_phase || "☀️ day";
  const weatherIcons = { clear: "☀️ clear", rain: "🌧️ rain", storm: "⛈️ storm" };
  document.getElementById("weather-badge").textContent = weatherIcons[state.weather] || state.weather;
  document.getElementById("integrity-badge").textContent = `🧱 ${state.house_integrity ?? 100}%`;

  const llmBadge = document.getElementById("llm-badge");
  llmBadge.textContent = state.llm_enabled ? "OpenRouter" : "Offline Policy";
  llmBadge.classList.toggle("live", !!state.llm_enabled);

  document.getElementById("cfg-mode").value = state.mode || "coop";
  document.getElementById("cfg-agents").value = String(state.num_agents || 2);
  document.getElementById("cfg-fog").checked = !!state.fog_of_war;

  renderGrid(state);

  document.getElementById("last-event").textContent = state.last_event || "";
  document.getElementById("house-pct").textContent = `${state.progress_pct}%`;
  document.getElementById("house-bar").style.width = `${state.progress_pct}%`;

  const stagesEl = document.getElementById("stages-list");
  stagesEl.innerHTML = "";
  (state.house_stages || []).forEach((st, idx) => {
    const pill = document.createElement("div");
    pill.className = "stage-pill";
    if (idx < state.house_stage_idx) pill.classList.add("done");
    else if (idx === state.house_stage_idx && !state.goal_done) pill.classList.add("active");
    pill.textContent = lang === "uk" ? st.label_uk : st.label_en;
    stagesEl.appendChild(pill);
  });

  // Agent cards
  const cardsEl = document.getElementById("agents-cards");
  cardsEl.innerHTML = "";
  const brainById = new Map((state.agents_brain || []).map((b) => [b.agent_id, b]));
  (state.agents || []).forEach((ag) => {
    const brain = brainById.get(ag.agent_id);
    const reserve = brain?.self_config?.energy_reserve ?? 20;
    const ver = brain?.self_config?.version ?? 1;
    const domDrive = brain?.drives?.dominant ? `${brain.drives.dominant}` : "curiosity";
    const personalHtml = brain?.personal_goal
      ? `<div class="agent-meta" style="color:var(--warn)">📌 ${brain.personal_goal}</div>`
      : "";
    const selfGoalHtml = brain?.self_goal
      ? `<div class="agent-meta" style="color:var(--good)">🎯 ${brain.self_goal}</div>`
      : "";
    const stats = ag.stats || {};
    const card = document.createElement("div");
    card.className = "agent-card";
    card.innerHTML = `
      <div class="agent-head">
        <span style="color:${ag.color}">${ag.agent_id} (${ag.persona})</span>
        <span>⚡${ag.energy} ❤️${ag.hp ?? 100} 🧠${ag.morale ?? 85}</span>
      </div>
      <div class="agent-inv">🪵${ag.inventory.wood} 🪨${ag.inventory.stone} ⛓️${ag.inventory.iron} ⛏️${ag.inventory.pickaxe} | 🗺️${ag.explored_pct}% (${stats.known_nodes ?? 0} nodes)</div>
      <div class="mini-track"><div class="mini-fill" style="width:${ag.explored_pct}%; background:${ag.color}"></div></div>
      <div class="agent-stats">⛏️${stats.gathered ?? 0} · 🏗️${stats.built ?? 0} · 🔧${stats.repaired ?? 0} · 🤝${stats.helped ?? 0} · 📦${stats.crates ?? 0}</div>
      <div class="agent-meta">Stage: ${ag.stage_idx}/4 | drive: ${domDrive} | v${ver} reserve≥${reserve}</div>
      ${personalHtml}
      ${selfGoalHtml}
    `;
    cardsEl.appendChild(card);
  });

  // Chat log (chronological messenger order, auto-scroll to newest)
  const chatEl = document.getElementById("chat-log");
  chatEl.innerHTML = "";
  const chats = state.chat_log || [];
  if (chats.length === 0) {
    chatEl.innerHTML = `<div class="chat-item" style="color:var(--muted)">No peer messages yet.</div>`;
  } else {
    chats.forEach((c) => {
      const div = document.createElement("div");
      const sender = String(c.from || "Agent");
      div.className = `chat-item from-${sender.toLowerCase()}`;
      div.innerHTML = `<span class="chat-sender">[T${c.tick}] ${sender}:</span>`;
      const span = document.createElement("span");
      span.textContent = c.text;
      div.appendChild(span);
      chatEl.appendChild(div);
    });
    chatEl.scrollTop = chatEl.scrollHeight;
  }

  // Episodes + Playbook
  const eps = state.episodes_history || [];
  document.getElementById("episodes-count").textContent = `${eps.length} rounds`;
  const epBar = document.getElementById("episodes-bar");
  epBar.innerHTML = "";
  eps.forEach((ep, i) => {
    const p = document.createElement("span");
    p.className = `ep-pill ${ep.won ? "won" : ""}`;
    const prev = i > 0 ? eps[i - 1].avg_score : null;
    const sc = ep.avg_score !== undefined ? `${ep.avg_score}pts` : "";
    let deltaStr = "";
    if (prev !== null && prev !== undefined && ep.avg_score !== undefined) {
      const d = (ep.avg_score - prev).toFixed(1);
      deltaStr = d >= 0 ? ` ▲+${d}` : ` ▼${d}`;
    }
    p.textContent = `R${ep.episode}: ${ep.won ? "WIN" : "END"} ${ep.ticks}t ${sc}${deltaStr}`;
    epBar.appendChild(p);
  });

  const pbEl = document.getElementById("playbook-list");
  pbEl.innerHTML = "";
  const seenRules = new Set();
  (state.agents_brain || []).forEach((b) => {
    (b.playbook || []).forEach((r) => {
      if (seenRules.has(r.rule)) return;
      seenRules.add(r.rule);
      const item = document.createElement("div");
      item.className = "rule-item";
      item.innerHTML = `<span class="rule-scope">[${r.scope} · ${Math.round(r.confidence * 100)}%]</span>${r.rule}`;
      pbEl.appendChild(item);
    });
  });
  if (seenRules.size === 0) {
    pbEl.innerHTML = `<div class="rule-item" style="color:var(--muted)">Complete a round or click Auto-Train to distill Playbook rules.</div>`;
  }

  // Action log (end of renderState)
  const logEl = document.getElementById("action-log");
  logEl.innerHTML = "";
  (state.history || []).slice().reverse().forEach((h) => {
    const entry = document.createElement("div");
    entry.className = "log-entry";
    entry.innerHTML = `
      <div class="log-top">
        <span>[T${h.tick}] ${h.agent_id}: ${h.action}${h.arg ? "(" + h.arg + ")" : ""}</span>
        <span>${h.mode || ""}</span>
      </div>
      <div class="log-thought">${h.thought || ""}</div>
      <div class="log-res ${h.ok ? "ok" : "fail"}">${h.result || ""}</div>
    `;
    logEl.appendChild(entry);
  });
}

function syncPolling(isRunning) {
  if (isRunning && !pollTimer) {
    pollTimer = setInterval(() => {
      refreshState().catch(() => {});
    }, 1000);
  } else if (!isRunning && pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

async function refreshState() {
  const q = new URLSearchParams({ view_as: currentViewAs() });
  if (activeSessionId) q.set("session_id", activeSessionId);
  const state = await api(`/api/world/state?${q.toString()}`);
  renderState(state);
}

async function doStep() {
  if (stepping) return;
  stepping = true;
  try {
    const state = await api("/api/world/step", "POST", {
      session_id: activeSessionId,
      view_as: currentViewAs(),
    });
    renderState(state);
  } finally {
    stepping = false;
  }
}

async function startSession() {
  const state = await api("/api/world/sessions/start", "POST", {
    session_id: activeSessionId,
    view_as: currentViewAs(),
  });
  renderState(state);
}

async function pauseSession() {
  const state = await api("/api/world/sessions/pause", "POST", {
    session_id: activeSessionId,
    view_as: currentViewAs(),
  });
  renderState(state);
}

function collectBuilderPayload() {
  const mainGoal = (document.getElementById("cfg-main-goal")?.value || "").trim() || null;
  const agentConfigs = [
    {
      persona: document.getElementById("ag-alpha-persona")?.value || "collaborator",
      personal_goal: (document.getElementById("ag-alpha-goal")?.value || "").trim(),
    },
    {
      persona: document.getElementById("ag-beta-persona")?.value || "pragmatic",
      personal_goal: (document.getElementById("ag-beta-goal")?.value || "").trim(),
    },
    {
      persona: document.getElementById("ag-gamma-persona")?.value || "opportunist",
      personal_goal: (document.getElementById("ag-gamma-goal")?.value || "").trim(),
    },
  ];
  return { main_goal: mainGoal, agent_configs: agentConfigs };
}

async function resetWithConfig() {
  const extra = collectBuilderPayload();
  const state = await api("/api/world/reset", "POST", {
    session_id: activeSessionId,
    mode: document.getElementById("cfg-mode").value,
    num_agents: parseInt(document.getElementById("cfg-agents").value, 10),
    fog_of_war: document.getElementById("cfg-fog").checked,
    ...extra,
    view_as: currentViewAs(),
  });
  renderState(state);
}

document.getElementById("lang-en").addEventListener("click", () => setLang("en"));
document.getElementById("lang-uk").addEventListener("click", () => setLang("uk"));
document.getElementById("btn-auto").addEventListener("click", startSession);
document.getElementById("btn-pause").addEventListener("click", pauseSession);
document.getElementById("btn-step").addEventListener("click", doStep);
document.getElementById("btn-reset").addEventListener("click", resetWithConfig);
document.getElementById("btn-apply-builder").addEventListener("click", resetWithConfig);
document.getElementById("cfg-mode").addEventListener("change", resetWithConfig);
document.getElementById("cfg-agents").addEventListener("change", resetWithConfig);
document.getElementById("cfg-fog").addEventListener("change", resetWithConfig);
document.getElementById("cfg-view").addEventListener("change", refreshState);

document.getElementById("btn-new-session").addEventListener("click", async () => {
  const extra = collectBuilderPayload();
  const state = await api("/api/world/sessions", "POST", {
    mode: document.getElementById("cfg-mode").value,
    num_agents: parseInt(document.getElementById("cfg-agents").value, 10),
    fog_of_war: document.getElementById("cfg-fog").checked,
    ...extra,
    auto_start: true,
    view_as: currentViewAs(),
  });
  renderState(state);
});

document.getElementById("chat-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const inp = document.getElementById("chat-input");
  const text = inp.value.trim();
  if (!text) return;
  inp.value = "";
  const state = await api("/api/world/chat", "POST", {
    session_id: activeSessionId,
    text,
    view_as: currentViewAs(),
  });
  renderState(state);
});

document.getElementById("btn-train").addEventListener("click", async () => {
  const btn = document.getElementById("btn-train");
  btn.disabled = true;
  try {
    const state = await api("/api/world/train", "POST", {
      session_id: activeSessionId,
      episodes: 3,
      view_as: currentViewAs(),
    });
    renderState(state);
  } finally {
    btn.disabled = false;
  }
});

document.querySelectorAll("[data-event]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const kind = btn.getAttribute("data-event");
    const state = await api("/api/world/event", "POST", {
      session_id: activeSessionId,
      kind,
      view_as: currentViewAs(),
    });
    renderState(state);
  });
});

setLang(lang);
refreshState();
