(() => {
  "use strict";

  const el = {
    sseDot: document.getElementById("sse-dot"),
    selfGoalLine: document.getElementById("self-goal-line"),
    sessionSelect: document.getElementById("session-select"),
    badgeEpoch: document.getElementById("badge-epoch"),
    badgeIdle: document.getElementById("badge-idle"),
    badgeLlm: document.getElementById("badge-llm"),
    badgeTick: document.getElementById("badge-tick"),
    badgeThread: document.getElementById("badge-thread"),
    statusNote: document.getElementById("status-note"),
    btnTick: document.getElementById("btn-tick"),
    btnHb: document.getElementById("btn-hb"),
    btnRollover: document.getElementById("btn-rollover"),
    btnReset: document.getElementById("btn-reset"),
    perceiveForm: document.getElementById("perceive-form"),
    perceiveInput: document.getElementById("perceive-input"),
    btnSend: document.getElementById("btn-send"),
    traceList: document.getElementById("trace-list"),
    workersCount: document.getElementById("workers-count"),
    gateEpoch: document.getElementById("gate-epoch"),
    gateIdle: document.getElementById("gate-idle"),
    gateUrge: document.getElementById("gate-urge"),
    sessionsRoster: document.getElementById("sessions-roster"),
    slicesView: document.getElementById("slices-view"),
    workersList: document.getElementById("workers-list"),
    innerSection: document.getElementById("inner-section"),
    lastInnerBox: document.getElementById("last-inner-box"),
    handoffSection: document.getElementById("handoff-section"),
    lastHandoffBox: document.getElementById("last-handoff-box"),
    modeBadge: document.getElementById("mode-badge"),
    soulGate: document.getElementById("soul-gate"),
    willBanner: document.getElementById("will-banner"),
    soulBars: document.getElementById("soul-bars"),
    habitatTemperament: document.getElementById("habitat-temperament"),
    graphSubgraph: document.getElementById("graph-subgraph"),
    invariantsList: document.getElementById("invariants-list"),
    compactedSummary: document.getElementById("compacted-summary"),
    puppetsCount: document.getElementById("puppets-count"),
    puppetsList: document.getElementById("puppets-list"),
    filesCount: document.getElementById("files-count"),
    filesList: document.getElementById("files-list"),
    playbookList: document.getElementById("playbook-list"),
  };

  let hbRunning = false;

  const COMMANDS = {
    "/tick": { method: "POST", path: "/api/brain/tick", body: { force: true }, note: "Один крок мозку" },
    "/hb": { method: "POST", path: "/api/brain/heartbeat", body: { action: "start", interval_s: 4.0 }, note: "Heartbeat ON" },
    "/pause": { method: "POST", path: "/api/brain/heartbeat", body: { action: "pause" }, note: "Heartbeat пауза" },
    "/rollover": { method: "POST", path: "/api/brain/rollover", body: {}, note: "Rollover сегмента Master" },
    "/habitat": { method: "POST", path: "/api/brain/reset", body: { mode: "habitat" }, note: "Режим Digital Habitat" },
    "/reset": { method: "POST", path: "/api/brain/reset", body: {}, note: "Скинути стан сесії" },
    "/repo": { method: "POST", path: "/api/brain/seed-repo", body: {}, note: "Скопіювати власний код у workspace" },
  };

  function esc(val) {
    return String(val ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function setBusy(busy, note) {
    el.btnSend.disabled = busy;
    if (note) el.statusNote.textContent = note;
  }

  function activeSessionId() {
    return el.sessionSelect.value || "default";
  }

  async function api(path, options = {}) {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `HTTP ${res.status}`);
    }
    return data;
  }

  async function loadSessions() {
    try {
      const data = await api("/api/brain/sessions");
      const items = Array.isArray(data.sessions) ? data.sessions : [];
      if (!items.length) return;
      const prev = el.sessionSelect.value;
      el.sessionSelect.innerHTML = items
        .map((s) => `<option value="${esc(s.session_id)}">${esc(s.session_id)} (${esc(s.mode)})</option>`)
        .join("");
      if (prev && items.some((s) => s.session_id === prev)) {
        el.sessionSelect.value = prev;
      }
    } catch {
      // keep default option
    }
  }

  function renderHeader(state) {
    const goal = state.self_goal || state.personal_goal || "Вільне життя · очікування імпульсу";
    el.selfGoalLine.textContent = goal;
    el.badgeTick.textContent = `Tick ${state.tick ?? 0}`;
    const seq = state.seq ?? 0;
    const gate = state.gate || {};
    const epoch = gate.epoch ?? 0;
    const idleState = gate.idle_state || "open";
    el.badgeEpoch.textContent = `seg ${seq} · ep ${epoch}`;
    el.badgeIdle.textContent = `idle: ${idleState}`;
    el.badgeIdle.className = `badge ${idleState === "open" ? "badge-ok" : "badge-warn"}`;
    el.badgeThread.textContent = state.thread_id || `brain:${activeSessionId()}:${seq}`;

    el.badgeLlm.textContent = state.llm_enabled ? "LLM Online" : "Offline";
    el.badgeLlm.className = `badge ${state.llm_enabled ? "badge-ok" : "badge-muted"}`;

    hbRunning = Boolean(state.heartbeat_running);
    el.btnHb.textContent = hbRunning ? "Pause HB" : "Heartbeat";
  }

  function renderSessionsAndGate(state) {
    const gate = state.gate || {};
    el.gateEpoch.textContent = String(gate.epoch ?? 0);
    el.gateIdle.textContent = String(gate.idle_state || "open");
    el.gateUrge.textContent = gate.urge_slot ? `${gate.urge_slot.origin}` : "порожньо";

    const roster = state.sessions_roster || {};
    const rosterEntries = Object.entries(roster);
    if (!rosterEntries.length) {
      el.sessionsRoster.innerHTML = `<div class="empty-state">Немає активних сесій.</div>`;
    } else {
      el.sessionsRoster.innerHTML = rosterEntries
        .map(([id, info]) => {
          const st = String(info.status || "SILENT");
          const badgeCls =
            st === "active" || st.startsWith("SPEAK")
              ? st.includes("risk")
                ? "badge-warn"
                : "badge-ok"
              : "badge-muted";
          const revPart = info.rev !== undefined ? `rev ${info.rev}` : "";
          const detailPart = info.detail ? String(info.detail) : "";
          const meta = [revPart, detailPart].filter(Boolean).join(" · ") || String(info.role || "");
          return `<div class="row-item">
            <span><strong>${esc(id)}</strong> <span class="muted">(${esc(info.role)})</span> · ${esc(meta)}</span>
            <span class="badge ${badgeCls}">${esc(st)}</span>
          </div>`;
        })
        .join("");
    }

    const slices = state.slices || {};
    const rel = slices.rel || {};
    const self = slices.self || {};
    const world = slices.world || {};
    const revs = slices.revs || {};
    const quotes = Array.isArray(rel.live_quotes) ? rel.live_quotes : [];
    const exemplars = Array.isArray(self.voice_exemplars) ? self.voice_exemplars : [];
    const sliceRows = [
      `<div class="row-item"><span><strong>S_self</strong> (rev ${esc(revs.self ?? 0)}) · voice: ${esc(exemplars.length)} · will: ${esc(self.will_mode || "—")}</span></div>`,
      `<div class="row-item"><span><strong>S_rel</strong> (rev ${esc(revs.rel ?? 0)}) · quotes: ${esc(quotes.slice(-1)[0] ? "«" + quotes.slice(-1)[0].slice(0, 60) + "»" : "—")}</span></div>`,
      `<div class="row-item"><span><strong>S_world</strong> (rev ${esc(revs.world ?? 0)}) · known_files: ${esc(world.known_files ?? 0)}</span></div>`,
    ];
    el.slicesView.innerHTML = sliceRows.join("");

    const workers = Array.isArray(state.workers) ? state.workers : [];
    el.workersCount.textContent = `${workers.length} active`;
    el.workersCount.className = `badge ${workers.length ? "badge-accent" : "badge-muted"}`;
    if (!workers.length) {
      el.workersList.innerHTML = `<div class="empty-state">Немає активних фонових воркерів.</div>`;
    } else {
      el.workersList.innerHTML = workers
        .map(
          (w) =>
            `<div class="row-item"><span><strong>${esc(w.job_id)}</strong> · ${esc(w.goal)}</span><span class="badge badge-accent">${esc(w.status)}</span></div>`
        )
        .join("");
    }

    if (state.last_inner) {
      el.innerSection.hidden = false;
      el.lastInnerBox.textContent = state.last_inner;
    } else {
      el.innerSection.hidden = true;
    }

    if (state.last_handoff) {
      el.handoffSection.hidden = false;
      el.lastHandoffBox.textContent = state.last_handoff;
    } else {
      el.handoffSection.hidden = true;
    }
  }

  function renderSoulAndEnv(state) {
    const soul = state.soul || {};
    const umwelt = state.umwelt || {};
    const habitat = state.habitat || {};

    el.modeBadge.textContent = state.mode || "free_life";
    const gateOpen = umwelt.will && umwelt.will.volition_gate_open;
    const gateVal = soul.gate || (gateOpen ? "open" : "closed");
    el.soulGate.textContent = `gate: ${gateVal}`;
    el.soulGate.className = `badge ${gateVal === "open" || gateVal === "wake" ? "badge-ok" : "badge-muted"}`;

    const will = umwelt.will || {};
    el.willBanner.textContent = will.mode
      ? `WILL: ${will.mode} (${Number(will.resolve ?? 0).toFixed(2)}) — ${will.commitment || "без цілі"}`
      : "WILL: —";

    const intero = umwelt.interoception || {};
    const affect = soul.affect || {};
    const metrics = [
      ["Coherence", intero.coherence ?? 1.0],
      ["Vitality", intero.vitality ?? 1.0],
      ["Uncertainty", intero.uncertainty ?? 0.0],
      ["Energy", affect.energy ?? 0.7],
    ];
    el.soulBars.innerHTML = metrics
      .map(([label, val]) => {
        const num = Math.max(0, Math.min(1, Number(val) || 0));
        return `<div class="bar-item">
          <div class="bar-head"><span>${esc(label)}</span><span>${(num * 100).toFixed(0)}%</span></div>
          <div class="bar-track"><div class="bar-fill" style="width:${(num * 100).toFixed(0)}%"></div></div>
        </div>`;
      })
      .join("");

    const temp = habitat.temperament || umwelt.temperament || {};
    const entries = Object.entries(temp);
    if (!entries.length) {
      el.habitatTemperament.innerHTML = `<span class="muted">Стандартний профіль</span>`;
    } else {
      el.habitatTemperament.innerHTML = entries
        .map(([k, v]) => `<span class="chip">${esc(k)}: ${Number(v).toFixed(2)}</span>`)
        .join("");
    }
  }

  function renderTrace(history) {
    const items = Array.isArray(history) ? history : [];
    if (!items.length) {
      el.traceList.innerHTML = `<div class="empty-state">Напиши повідомлення або натисни Tick, щоб запустити діалог.</div>`;
      return;
    }
    el.traceList.innerHTML = items
      .slice()
      .reverse()
      .map((item) => {
        const ok = item.ok !== false;
        const say = item.say ? `<div class="msg-say">${esc(item.say)}</div>` : "";
        const thought = item.thought ? `<div class="msg-thought">${esc(item.thought)}</div>` : "";
        const result = item.result ? `<div class="msg-result">${esc(item.result)}</div>` : "";
        const cls = item.say ? "say-card" : ok ? "" : "fail-card";
        return `<div class="msg-card ${cls}">
          <div class="msg-meta">
            <span class="msg-action">#${esc(item.tick ?? "?")} · ${esc(item.action || item.mode || "step")}</span>
            <span>${ok ? "ok" : "err"}</span>
          </div>
          ${say}${thought}${result}
        </div>`;
      })
      .join("");
  }

  function renderMemoryAndWorkspace(state) {
    const cg = state.context_graph || {};
    const nodes = Array.isArray(cg.active_nodes) ? cg.active_nodes : [];
    if (!nodes.length) {
      el.graphSubgraph.innerHTML = `<div class="empty-state">Граф: ${esc(cg.node_count ?? 0)} вузлів · ${esc(cg.edge_count ?? 0)} ребер.</div>`;
    } else {
      el.graphSubgraph.innerHTML = nodes
        .slice(0, 6)
        .map((n) => `<div class="row-item"><span>${esc(n.label || n.id)}</span><span class="badge badge-mono">${Number(n.score || 0).toFixed(2)}</span></div>`)
        .join("");
    }

    const inv = Array.isArray(state.pinned_invariants) ? state.pinned_invariants : [];
    el.invariantsList.innerHTML = inv.length
      ? inv.map((i) => `<li>${esc(i)}</li>`).join("")
      : `<li class="muted">Немає закріплених інваріантів</li>`;

    el.compactedSummary.textContent = state.compacted_summary || "Поки що порожньо.";

    const puppets = Array.isArray(state.puppets) ? state.puppets : [];
    el.puppetsCount.textContent = String(puppets.length);
    el.puppetsList.innerHTML = puppets.length
      ? puppets.map((p) => `<span class="chip">${esc(p.name || p)}</span>`).join("")
      : `<span class="muted">Немає синтезованих puppet-інструментів</span>`;

    const files = Array.isArray(state.files) ? state.files : [];
    el.filesCount.textContent = String(files.length);
    el.filesList.innerHTML = files.length
      ? files.map((f) => `<div class="row-item"><span class="chip">${esc(f)}</span></div>`).join("")
      : `<div class="empty-state">Робоча директорія порожня.</div>`;

    const rules = Array.isArray(state.rules) ? state.rules : [];
    el.playbookList.innerHTML = rules.length
      ? rules.map((r) => `<div class="row-item"><span>${esc(r.text || r.rule || r)}</span></div>`).join("")
      : `<div class="empty-state">Правил ще немає.</div>`;
  }

  function renderAll(state) {
    renderHeader(state);
    renderSessionsAndGate(state);
    renderSoulAndEnv(state);
    renderTrace(state.history);
    renderMemoryAndWorkspace(state);
  }

  async function refreshState() {
    try {
      const data = await api(`/api/brain/state?session_id=${encodeURIComponent(activeSessionId())}`);
      renderAll(data);
    } catch (err) {
      el.statusNote.textContent = `Помилка: ${err.message}`;
    }
  }

  async function runCommand(cmd) {
    if (cmd === "/help") {
      el.statusNote.textContent = "Команди: /tick, /hb, /pause, /rollover, /habitat, /reset, /repo";
      return;
    }
    const spec = COMMANDS[cmd];
    if (!spec) {
      el.statusNote.textContent = `Невідома команда: ${cmd}`;
      return;
    }
    setBusy(true, `${spec.note}…`);
    try {
      const data = await api(spec.path, {
        method: spec.method,
        body: JSON.stringify({ ...spec.body, session_id: activeSessionId() }),
      });
      renderAll(data);
      el.statusNote.textContent = spec.note;
    } catch (err) {
      el.statusNote.textContent = `Помилка: ${err.message}`;
    } finally {
      setBusy(false);
    }
  }

  el.btnTick.addEventListener("click", () => runCommand("/tick"));
  el.btnHb.addEventListener("click", () => runCommand(hbRunning ? "/pause" : "/hb"));
  el.btnRollover.addEventListener("click", () => runCommand("/rollover"));
  el.btnReset.addEventListener("click", () => runCommand("/reset"));

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".tab-panel").forEach((p) => {
        const active = p.id === `tab-${target}`;
        p.classList.toggle("active", active);
        p.hidden = !active;
      });
    });
  });

  el.perceiveForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = el.perceiveInput.value.trim();
    if (!text) return;
    el.perceiveInput.value = "";
    if (text.startsWith("/")) {
      await runCommand(text.split(/\s+/)[0].toLowerCase());
      return;
    }
    setBusy(true, "Думаю…");
    try {
      const data = await api("/api/brain/perceive", {
        method: "POST",
        body: JSON.stringify({ session_id: activeSessionId(), text, kind: "user" }),
      });
      renderAll(data);
      el.statusNote.textContent = "Готово";
    } catch (err) {
      el.statusNote.textContent = `Помилка: ${err.message}`;
    } finally {
      setBusy(false);
    }
  });

  function connectSse() {
    const es = new EventSource("/api/stream/brain");
    es.onopen = () => el.sseDot.classList.add("live");
    es.onerror = () => el.sseDot.classList.remove("live");
    const onEv = (ev) => {
      try {
        const data = JSON.parse(ev.data);
        if (!data.session_id || data.session_id === activeSessionId()) renderAll(data);
      } catch {
        // ignore parse errors
      }
    };
    es.addEventListener("brain.tick", onEv);
    es.addEventListener("brain.reset", onEv);
    es.addEventListener("brain.heartbeat", onEv);
  }

  el.sessionSelect.addEventListener("change", refreshState);
  loadSessions().then(refreshState);
  connectSse();
})();
