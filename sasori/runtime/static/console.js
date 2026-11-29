(() => {
  "use strict";

  const SOUL_AXES = [
    { key: "curiosity", label: "Curiosity", color: "#60a5fa" },
    { key: "boredom", label: "Boredom", color: "#fbbf24" },
    { key: "frustration", label: "Frustration", color: "#f87171" },
    { key: "satisfaction", label: "Satisfaction", color: "#34d399" },
    { key: "loneliness", label: "Loneliness", color: "#a78bfa" },
  ];

  const UMWELT_AXES = [
    { key: "vitality", label: "Vitality", color: "#34d399" },
    { key: "coherence", label: "Coherence", color: "#60a5fa" },
    { key: "uncertainty", label: "Uncertainty", color: "#a78bfa" },
    { key: "learning_progress", label: "Learning", color: "#fbbf24" },
    { key: "surprise", label: "Surprise", color: "#f87171" },
  ];

  const el = {
    sseDot: document.getElementById("sse-dot"),
    selfGoalLine: document.getElementById("self-goal-line"),
    badgeLlm: document.getElementById("badge-llm"),
    badgeTick: document.getElementById("badge-tick"),
    sessionSelect: document.getElementById("session-select"),
    statusNote: document.getElementById("status-note"),
    perceiveForm: document.getElementById("perceive-form"),
    perceiveInput: document.getElementById("perceive-input"),
    btnSend: document.getElementById("btn-send"),
    traceList: document.getElementById("trace-list"),
    puppetsCount: document.getElementById("puppets-count"),
    puppetsList: document.getElementById("puppets-list"),
    filesList: document.getElementById("files-list"),
    soulGate: document.getElementById("soul-gate"),
    soulBars: document.getElementById("soul-bars"),
    habitatTemperament: document.getElementById("habitat-temperament"),
    habitatChallenges: document.getElementById("habitat-challenges"),
    habitatJournal: document.getElementById("habitat-journal"),
    modeBadge: document.getElementById("mode-badge"),
    desiresList: document.getElementById("desires-list"),
    graphSubgraph: document.getElementById("graph-subgraph"),
    invariantsList: document.getElementById("invariants-list"),
    compactedSummary: document.getElementById("compacted-summary"),
    playbookList: document.getElementById("playbook-list"),
  };

  // Behavior is text, not buttons. Every slash-command maps to one API action;
  // anything else is a message to the brain.
  const COMMANDS = {
    "/help": { help: "Список команд" },
    "/tick": { method: "POST", path: "/api/brain/tick", body: { force: true }, note: "Один крок мозку" },
    "/hb": { method: "POST", path: "/api/brain/heartbeat", body: { action: "start", interval_s: 4.0 }, note: "Heartbeat ON" },
    "/pause": { method: "POST", path: "/api/brain/heartbeat", body: { action: "pause" }, note: "Heartbeat пауза" },
    "/habitat": { method: "POST", path: "/api/brain/reset", body: { mode: "habitat" }, note: "Режим Digital Habitat" },
    "/reset": { method: "POST", path: "/api/brain/reset", body: {}, note: "Скинути стан сесії" },
    "/repo": { method: "POST", path: "/api/brain/seed-repo", body: {}, note: "Скопіювати власний код у workspace" },
  };

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function setBusy(busy, note) {
    el.btnSend.disabled = busy;
    if (note) el.statusNote.textContent = note;
  }

  async function api(path, options = {}) {
    const resp = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    if (!resp.ok) {
      const text = await resp.text();
      throw new Error(`${resp.status}: ${text}`);
    }
    return resp.json();
  }

  function activeSessionId() {
    const v = (el.sessionSelect && el.sessionSelect.value) || "";
    return v || "default";
  }

  async function loadSessions() {
    try {
      const data = await api("/api/brain/sessions");
      const sessions = (data.sessions || []).map((s) => ({
        id: s.session_id,
        persona: s.persona || "",
      }));
      if (!sessions.some((s) => s.id === "default")) sessions.unshift({ id: "default", persona: "" });
      if (!sessions.some((s) => s.id === activeSessionId())) sessions.push({ id: activeSessionId(), persona: "" });
      if (el.sessionSelect) {
        const current = activeSessionId();
        el.sessionSelect.innerHTML = sessions
          .map((s) => {
            const label = s.persona ? `${s.id} · ${esc(s.persona)}` : s.id;
            return `<option value="${esc(s.id)}"${s.id === current ? " selected" : ""}>${label}</option>`;
          })
          .join("");
      }
    } catch {
      /* console unreachable or sessions not ready */
    }
  }

  function renderHeader(state) {
    if (state.llm_enabled) {
      el.badgeLlm.textContent = "OpenRouter";
      el.badgeLlm.className = "badge badge-ok";
    } else {
      el.badgeLlm.textContent = "Offline";
      el.badgeLlm.className = "badge badge-warn";
    }
    el.badgeTick.textContent = `Tick ${state.tick ?? 0}`;
    el.selfGoalLine.textContent = state.self_goal
      ? `Ціль: ${state.self_goal}`
      : state.mode === "habitat"
        ? "Digital Habitat · відкрита цифрова лабораторія"
        : state.mode === "life_sim"
          ? "Симуляція життя"
          : "Вільне життя · автономний когнітивний цикл";
    if (el.modeBadge) el.modeBadge.textContent = state.mode || "free_life";
    if (state.status === "sleep") el.statusNote.textContent = "Сон (gate: sleep)";
  }

  function renderSoul(soul, umwelt) {
    const data = soul || {};
    const hasUmwelt = umwelt && typeof umwelt === "object" && umwelt.interoception;
    const axes = hasUmwelt ? UMWELT_AXES : SOUL_AXES;
    const drives = hasUmwelt
      ? umwelt.interoception
      : (data.affect && typeof data.affect === "object" && data.affect) ||
        (data.drives && typeof data.drives === "object" && data.drives) ||
        data;

    if (hasUmwelt && umwelt.will) {
      const w = umwelt.will;
      const gateTag = w.volition_gate_open ? " · GATE OPEN" : "";
      el.soulGate.textContent = `WILL: ${w.mode} (${Number(w.resolve ?? 0.55).toFixed(2)})${gateTag}`;
      el.soulGate.className =
        w.mode === "STILLNESS"
          ? "badge badge-muted"
          : w.volition_gate_open
            ? "badge badge-warn"
            : "badge badge-accent";
    } else {
      const gate = data.gate || data.gate_decision || "awake";
      el.soulGate.textContent = `gate: ${gate}`;
      el.soulGate.className = gate === "sleep" ? "badge badge-muted" : "badge badge-accent";
    }

    el.soulBars.innerHTML = axes.map((axis) => {
      const raw = Number(drives[axis.key] ?? 0);
      const pct = Math.max(0, Math.min(100, Math.round(raw * 100)));
      return `
        <div class="soul-row">
          <span class="soul-label">${axis.label}</span>
          <div class="bar-track">
            <div class="bar-fill" style="width:${pct}%;background:${axis.color};"></div>
          </div>
          <span class="soul-val">${raw.toFixed(2)}</span>
        </div>
      `;
    }).join("");

    if (hasUmwelt && umwelt.will) {
      const w = umwelt.will;
      const threads = Array.isArray(umwelt.threads) ? umwelt.threads : [];
      const activeThreads = threads.filter((t) => t && t.status === "active");
      const rows = [
        `
          <div class="desire-item dominant">
            <span class="desire-name">★ [${esc(w.mode)}] ${esc(w.commitment)}</span>
            <span class="desire-score">${Number(w.resolve ?? 0.55).toFixed(2)}</span>
          </div>
        `,
      ];
      activeThreads.slice(0, 5).forEach((t) => {
        if (t.title !== w.commitment) {
          rows.push(`
            <div class="desire-item">
              <span class="desire-name">[${esc(t.mode)}] ${esc(t.title)}</span>
              <span class="desire-score">${Number(t.priority ?? 0.5).toFixed(2)}</span>
            </div>
          `);
        }
      });
      el.desiresList.innerHTML = rows.join("");
      return;
    }

    const rawDesires = data.desires || data.competing_desires || [];
    const dominant = data.dominant_desire || "";
    const domKey =
      typeof dominant === "object" && dominant !== null
        ? String(dominant.id || dominant.kind || dominant.name || "")
        : String(dominant || "");
    const desires = Array.isArray(rawDesires)
      ? rawDesires
      : Object.entries(rawDesires).map(([name, score]) => ({ name, score }));

    if (!desires.length) {
      el.desiresList.innerHTML = '<div class="empty-state">Немає активних бажань.</div>';
      return;
    }

    el.desiresList.innerHTML = desires
      .map((d, idx) => {
        const name =
          typeof d === "string"
            ? d
            : d.label
              ? `${d.kind || "desire"}: ${d.label}`
              : d.name || d.kind || d.goal || `desire-${idx}`;
        const key = typeof d === "object" && d !== null ? String(d.id || d.kind || d.name || "") : name;
        const score = typeof d === "object" && d !== null ? Number(d.score ?? d.priority ?? d.weight ?? 0) : 0;
        const isDom = domKey ? key === domKey || name === domKey : idx === 0;
        return `
          <div class="desire-item ${isDom ? "dominant" : ""}">
            <span class="desire-name">${isDom ? "★ " : ""}${esc(name)}</span>
            <span class="desire-score">${score.toFixed(2)}</span>
          </div>
        `;
      })
      .join("");
  }

  function renderTrace(history) {
    const items = Array.isArray(history) ? [...history].reverse() : [];
    if (!items.length) {
      el.traceList.innerHTML = '<div class="empty-state">Історія кроків порожня.</div>';
      return;
    }
    el.traceList.innerHTML = items
      .map((item) => {
        const say = item.say ? `<div class="trace-say">${esc(item.say)}</div>` : "";
        const thought = item.thought ? `<div class="trace-thought">💭 ${esc(item.thought)}</div>` : "";
        const actionLine = item.action
          ? `${item.action}(${item.arg || ""}) → ${item.result || ""}`
          : item.result || "idle";
        return `
          <div class="trace-item">
            <div class="trace-meta">
              <span>tick #${esc(item.tick)}</span>
              <span>${esc(item.mode || "offline")}</span>
            </div>
            ${say}
            ${thought}
            <div class="trace-action ${item.ok ? "ok" : ""}">${esc(actionLine)}</div>
          </div>
        `;
      })
      .join("");
  }

  function renderWorkspace(files, puppets) {
    const puppetArr = Array.isArray(puppets) ? puppets : [];
    el.puppetsCount.textContent = `${puppetArr.length} puppets`;
    el.puppetsList.innerHTML = puppetArr.length
      ? puppetArr
          .map((p) => {
            const label = String(p).startsWith("puppet:") ? String(p) : `puppet:${p}`;
            return `<span class="puppet-tag">${esc(label)}</span>`;
          })
          .join("")
      : '<span class="muted">Немає синтезованих puppet-інструментів</span>';

    const entries = files && typeof files === "object" ? Object.entries(files) : [];
    if (!entries.length) {
      el.filesList.innerHTML = '<div class="empty-state">Робоча директорія порожня.</div>';
      return;
    }
    el.filesList.innerHTML = entries
      .map(
        ([name, content]) => `
          <div class="file-item">
            <div class="file-name">${esc(name)}</div>
            <pre class="file-preview">${esc(String(content).slice(0, 400))}</pre>
          </div>
        `
      )
      .join("");
  }

  function renderMemory(state) {
    const invariants = Array.isArray(state.pinned_invariants) ? state.pinned_invariants : [];
    el.invariantsList.innerHTML = invariants.length
      ? invariants.map((inv) => `<li>${esc(inv)}</li>`).join("")
      : '<li class="muted">Немає закріплених інваріантів</li>';

    el.compactedSummary.textContent = state.compacted_summary || "Поки що порожньо.";

    const rules = Array.isArray(state.playbook) ? state.playbook : [];
    if (!rules.length) {
      el.playbookList.innerHTML = '<div class="empty-state">Правил ще немає.</div>';
      return;
    }
    el.playbookList.innerHTML = rules
      .map((r) => {
        const text = typeof r === "string" ? r : r.rule || JSON.stringify(r);
        const conf = typeof r === "object" && r !== null ? Number(r.confidence ?? 0) : 0;
        const status =
          typeof r === "object" && r !== null && r.status
            ? String(r.status)
            : conf >= 0.7
              ? "verified"
              : "candidate";
        const cls = status === "verified" ? "verified" : "candidate";
        return `
          <div class="playbook-item">
            <span>${esc(text)}</span>
            <span class="rule-badge ${cls}">${esc(status)}</span>
          </div>
        `;
      })
      .join("");
  }

  function renderHabitat(habitat, umwelt) {
    const completed = habitat && Array.isArray(habitat.completed_challenges) ? habitat.completed_challenges.length : 0;
    const open = habitat && Array.isArray(habitat.open_challenges) ? habitat.open_challenges : [];
    const active = habitat && habitat.active_challenge;

    const temp = (umwelt && umwelt.temperament) || {};
    const tempEntries = [
      ["Epistemic", temp.epistemic],
      ["Order", temp.order],
      ["Ambition", temp.ambition],
      ["Social", temp.social],
    ];
    el.habitatTemperament.innerHTML = tempEntries
      .map(([k, v]) => `
        <div class="desire-item">
          <span class="desire-name">Temperament · ${esc(k)}</span>
          <span class="desire-score">${Number(v ?? 0.5).toFixed(2)}</span>
        </div>
      `)
      .join("");

    const comp = (umwelt && umwelt.competence) || {};
    const compRows = Object.values(comp).map((c) => `
      <div class="desire-item">
        <span class="desire-name">Skill: ${esc(c.family)} (${c.successes}/${c.attempts})</span>
        <span class="desire-score">LP ${Number(c.learning_progress ?? 0).toFixed(2)}</span>
      </div>
    `);
    const chRows = open.slice(0, 4).map((c) => `
      <div class="desire-item">
        <span class="desire-name">T${esc(c.tier)} · ${esc(c.id)}: ${esc(c.title)}</span>
        <span class="desire-score">open</span>
      </div>
    `);
    const activeRow = active
      ? `<div class="desire-item dominant"><span class="desire-name">★ Active: ${esc(active.id)} (T${esc(active.tier || 1)})</span><span class="desire-score">${esc(active.title || "")}</span></div>`
      : `<div class="desire-item"><span class="desire-name">Completed: ${completed} · Open: ${open.length}</span><span class="desire-score">—</span></div>`;
    el.habitatChallenges.innerHTML = [activeRow, ...compRows, ...chRows].join("") || '<div class="empty-state">Немає активних викликів.</div>';

    const journal = habitat && Array.isArray(habitat.journal) ? [...habitat.journal].reverse() : [];
    const openQ = umwelt && Array.isArray(umwelt.open_questions) ? umwelt.open_questions : [];
    const jRows = journal.slice(0, 4).map((j) => `
      <div class="desire-item">
        <span class="desire-name">📓 ${esc(j.title)}: ${esc(j.body)}</span>
        <span class="desire-score">T${esc(j.tick)}</span>
      </div>
    `);
    const qRows = openQ.slice(0, 2).map((q) => `
      <div class="desire-item">
        <span class="desire-name">💡 ${esc(q)}</span>
        <span class="desire-score">idea</span>
      </div>
    `);
    el.habitatJournal.innerHTML = jRows.concat(qRows).join("") || '<div class="empty-state">Журнал відкриттів поки порожній.</div>';
  }

  function renderContextGraph(cg) {
    if (!el.graphSubgraph) return;
    if (!cg || typeof cg !== "object" || (!cg.nodes_count && !(cg.top_nodes || []).length)) {
      el.graphSubgraph.innerHTML = '<div class="empty-state">Граф активації ще не запускався.</div>';
      return;
    }
    const header = `
      <div class="desire-item">
        <span class="desire-name">Graph: ${esc(cg.nodes_count ?? 0)} nodes · ${esc(cg.edges_count ?? 0)} edges</span>
        <span class="desire-score">PPR</span>
      </div>
    `;
    const nodeRows = (cg.top_nodes || []).slice(0, 5).map((n) => `
      <div class="desire-item">
        <span class="desire-name">◈ ${esc(n.kind)}:${esc(n.label)}</span>
        <span class="desire-score">${Number(n.score ?? 0).toFixed(2)}</span>
      </div>
    `);
    const toolRows = (cg.top_tools || []).slice(0, 4).map((t) => `
      <div class="desire-item">
        <span class="desire-name">⚙ tool:${esc(t.name)}</span>
        <span class="desire-score">${Number(t.score ?? 0).toFixed(2)}</span>
      </div>
    `);
    el.graphSubgraph.innerHTML = [header, ...nodeRows, ...toolRows].join("");
  }

  function renderAll(state) {
    if (!state || typeof state !== "object") return;
    renderHeader(state);
    renderSoul(state.soul, state.umwelt);
    renderTrace(state.history);
    renderWorkspace(state.files, state.puppets);
    renderHabitat(state.habitat, state.umwelt);
    renderContextGraph(state.context_graph);
    renderMemory(state);
  }

  async function refreshState() {
    try {
      const data = await api(`/api/brain/state?session_id=${encodeURIComponent(activeSessionId())}`);
      renderAll(data);
    } catch (err) {
      el.statusNote.textContent = `Помилка: ${err.message}`;
    }
  }

  function renderHelp() {
    const lines = Object.entries(COMMANDS).map(([cmd, def]) => {
      const note = def.note || def.help || "";
      return `<div class="desire-item"><span class="desire-name">${esc(cmd)}</span><span class="desire-score">${esc(note)}</span></div>`;
    });
    el.traceList.innerHTML = `
      <div class="trace-item">
        <div class="trace-meta"><span>Команди</span></div>
        ${lines.join("")}
      </div>`;
  }

  async function runCommand(cmd, rest) {
    if (cmd === "/help") {
      renderHelp();
      return;
    }
    const def = COMMANDS[cmd];
    if (!def || !def.path) {
      el.statusNote.textContent = `Невідома команда ${cmd}. /help`;
      return;
    }
    setBusy(true, def.note || "Команда...");
    try {
      const body = { ...def.body, session_id: activeSessionId() };
      const data = await api(def.path, { method: def.method, body: JSON.stringify(body) });
      renderAll(data);
      setBusy(false, def.note || "Готово");
    } catch (err) {
      setBusy(false, `Помилка: ${err.message}`);
    }
  }

  el.perceiveForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = el.perceiveInput.value.trim();
    if (!text) return;
    el.perceiveInput.value = "";

    // Text drives everything: a leading slash is a command, otherwise a message.
    if (text.startsWith("/")) {
      const [cmd, ...restArr] = text.split(/\s+/);
      await runCommand(cmd, restArr.join(" "));
      return;
    }

    try {
      setBusy(true, "Сприйняття...");
      const data = await api("/api/brain/perceive", {
        method: "POST",
        body: JSON.stringify({ session_id: activeSessionId(), text, kind: "user" }),
      });
      renderAll(data);
      setBusy(false, "Оброблено");
    } catch (err) {
      setBusy(false, `Помилка: ${err.message}`);
    }
  });

  function connectSse() {
    const es = new EventSource("/api/stream/brain");
    es.onopen = () => el.sseDot.classList.add("connected");
    es.onerror = () => el.sseDot.classList.remove("connected");
    const handleEvent = (ev) => {
      try {
        renderAll(JSON.parse(ev.data));
      } catch {
        refreshState();
      }
    };
    es.addEventListener("brain.tick", handleEvent);
    es.addEventListener("brain.reset", handleEvent);
    es.addEventListener("brain.heartbeat", handleEvent);
  }

  if (el.sessionSelect) {
    el.sessionSelect.addEventListener("change", refreshState);
  }

  loadSessions();
  refreshState();
  connectSse();
  setInterval(refreshState, 15000);
})();
