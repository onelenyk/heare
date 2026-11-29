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

  const LIFE_STAGE_LABELS = {
    infant: "👶 Немовля",
    crawler: "🐣 Повзає",
    walker: "🚶 Ходить",
    worker: "💼 На роботі",
  };

  const el = {
    sseDot: document.getElementById("sse-dot"),
    selfGoalLine: document.getElementById("self-goal-line"),
    badgeProfile: document.getElementById("badge-profile"),
    badgeLlm: document.getElementById("badge-llm"),
    badgeHeartbeat: document.getElementById("badge-heartbeat"),
    badgeTick: document.getElementById("badge-tick"),
    badgeBudget: document.getElementById("badge-budget"),
    sessionSelect: document.getElementById("session-select"),
    statusNote: document.getElementById("status-note"),
    btnHbStart: document.getElementById("btn-hb-start"),
    btnHbPause: document.getElementById("btn-hb-pause"),
    btnTick: document.getElementById("btn-tick"),
    btnHabitat: document.getElementById("btn-habitat"),
    btnReset: document.getElementById("btn-reset"),
    perceiveForm: document.getElementById("perceive-form"),
    perceiveKind: document.getElementById("perceive-kind"),
    perceiveInput: document.getElementById("perceive-input"),
    btnSend: document.getElementById("btn-send"),
    traceList: document.getElementById("trace-list"),
    puppetsCount: document.getElementById("puppets-count"),
    puppetsList: document.getElementById("puppets-list"),
    filesList: document.getElementById("files-list"),
    soulGate: document.getElementById("soul-gate"),
    soulBars: document.getElementById("soul-bars"),
    habitatCard: document.getElementById("habitat-card"),
    habitatBadge: document.getElementById("habitat-badge"),
    habitatTemperament: document.getElementById("habitat-temperament"),
    habitatChallenges: document.getElementById("habitat-challenges"),
    habitatJournal: document.getElementById("habitat-journal"),
    lifeCard: document.getElementById("life-card"),
    lifeStageBadge: document.getElementById("life-stage-badge"),
    lifeEnergyBar: document.getElementById("life-energy-bar"),
    lifeEnergyVal: document.getElementById("life-energy-val"),
    lifeXp: document.getElementById("life-xp"),
    lifeCredits: document.getElementById("life-credits"),
    lifeJobs: document.getElementById("life-jobs"),
    lifeNextHint: document.getElementById("life-next-hint"),
    desiresCount: document.getElementById("desires-count"),
    desiresList: document.getElementById("desires-list"),
    graphSubgraph: document.getElementById("graph-subgraph"),
    invariantsList: document.getElementById("invariants-list"),
    compactedSummary: document.getElementById("compacted-summary"),
    playbookList: document.getElementById("playbook-list"),
  };

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function setBusy(busy, note) {
    el.btnTick.disabled = busy;
    if (el.btnHabitat) el.btnHabitat.disabled = busy;
    el.btnReset.disabled = busy;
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
    el.badgeProfile.textContent = `Profile: ${state.profile || "local"}`;

    if (state.llm_enabled) {
      el.badgeLlm.textContent = "OpenRouter";
      el.badgeLlm.className = "badge badge-ok";
    } else {
      el.badgeLlm.textContent = "Offline";
      el.badgeLlm.className = "badge badge-warn";
    }

    if (state.heartbeat_running) {
      el.badgeHeartbeat.textContent = "Heartbeat ON";
      el.badgeHeartbeat.className = "badge badge-ok";
    } else {
      el.badgeHeartbeat.textContent = "Heartbeat OFF";
      el.badgeHeartbeat.className = "badge badge-muted";
    }

    el.badgeTick.textContent = `Tick ${state.tick ?? 0}`;

    const budget = state.budget || {};
    const spent = Number(budget.spent_total_usd ?? 0);
    const cap = Number(budget.total_cap_usd ?? 1);
    el.badgeBudget.textContent = `Budget $${spent.toFixed(4)} / $${cap.toFixed(2)}`;

    el.selfGoalLine.textContent = state.self_goal
      ? `Ціль: ${state.self_goal}`
      : state.mode === "habitat"
        ? "Digital Habitat · Відкрита цифрова лабораторія"
        : state.mode === "life_sim"
          ? "Симуляція життя · Немовля → Робота"
          : "Вільне життя · автономний когнітивний цикл";

    if (state.status === "sleep") {
      el.statusNote.textContent = "Сон (gate: sleep)";
    }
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
      el.soulGate.className =
        gate === "sleep" ? "badge badge-muted" : "badge badge-accent";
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
      el.desiresCount.textContent = String(activeThreads.length || 1);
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

    el.desiresCount.textContent = String(desires.length);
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
      el.traceList.innerHTML =
        '<div class="empty-state">Історія кроків порожня. Надішліть імпульс або запустіть Heartbeat.</div>';
      return;
    }

    el.traceList.innerHTML = items
      .map((item) => {
        const say = item.say ? `<div class="trace-say">${esc(item.say)}</div>` : "";
        const thought = item.thought
          ? `<div class="trace-thought">💭 ${esc(item.thought)}</div>`
          : "";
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

  function renderLife(life) {
    if (!el.lifeCard) return;
    if (!life || typeof life !== "object") {
      el.lifeCard.style.display = "none";
      return;
    }
    el.lifeCard.style.display = "";
    const stageKey = String(life.stage || "infant");
    el.lifeStageBadge.textContent = LIFE_STAGE_LABELS[stageKey] || stageKey;

    const rawEnergy = Number(life.energy ?? 1);
    const pct =
      rawEnergy <= 1.0
        ? Math.max(0, Math.min(100, Math.round(rawEnergy * 100)))
        : Math.max(0, Math.min(100, Math.round(rawEnergy)));
    el.lifeEnergyBar.style.width = `${pct}%`;
    el.lifeEnergyBar.style.background =
      pct > 40 ? "var(--green)" : pct > 20 ? "var(--amber)" : "var(--red)";
    el.lifeEnergyVal.textContent = `${pct}%`;

    el.lifeXp.textContent = String(life.xp ?? 0);
    el.lifeCredits.textContent = String(life.credits ?? 0);
    el.lifeJobs.textContent = String(life.jobs_completed ?? 0);
    el.lifeNextHint.textContent = life.next_stage_hint ? String(life.next_stage_hint) : "";
  }

  function renderHabitat(habitat, umwelt) {
    if (!el.habitatCard) return;
    if (!habitat || typeof habitat !== "object") {
      el.habitatCard.style.display = "none";
      return;
    }
    el.habitatCard.style.display = "";
    const completed = Array.isArray(habitat.completed_challenges) ? habitat.completed_challenges.length : 0;
    const open = Array.isArray(habitat.open_challenges) ? habitat.open_challenges : [];
    const active = habitat.active_challenge;
    el.habitatBadge.textContent = active
      ? `Active: ${active.id} (T${active.tier || 1})`
      : `Completed: ${completed} · Open: ${open.length}`;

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
    el.habitatChallenges.innerHTML =
      compRows.concat(chRows).join("") || '<div class="empty-state">Немає активних викликів.</div>';

    const journal = Array.isArray(habitat.journal) ? [...habitat.journal].reverse() : [];
    const openQ = Array.isArray(umwelt && umwelt.open_questions) ? umwelt.open_questions : [];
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
    el.habitatJournal.innerHTML =
      jRows.concat(qRows).join("") || '<div class="empty-state">Журнал відкриттів поки порожній.</div>';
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
    renderHabitat(state.habitat, state.umwelt);
    renderLife(state.life);
    renderSoul(state.soul, state.umwelt);
    renderTrace(state.history);
    renderWorkspace(state.files, state.puppets);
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

  el.btnHbStart.addEventListener("click", async () => {
    try {
      setBusy(true, "Запуск Heartbeat...");
      const data = await api("/api/brain/heartbeat", {
        method: "POST",
        body: JSON.stringify({ session_id: activeSessionId(), action: "start", interval_s: 4.0 }),
      });
      renderAll(data);
      setBusy(false, "Heartbeat активний");
    } catch (err) {
      setBusy(false, `Помилка: ${err.message}`);
    }
  });

  el.btnHbPause.addEventListener("click", async () => {
    try {
      setBusy(true, "Пауза Heartbeat...");
      const data = await api("/api/brain/heartbeat", {
        method: "POST",
        body: JSON.stringify({ session_id: activeSessionId(), action: "pause" }),
      });
      renderAll(data);
      setBusy(false, "Heartbeat на паузі");
    } catch (err) {
      setBusy(false, `Помилка: ${err.message}`);
    }
  });

  el.btnTick.addEventListener("click", async () => {
    try {
      setBusy(true, "Виконання кроку...");
      const data = await api("/api/brain/tick", {
        method: "POST",
        body: JSON.stringify({ session_id: activeSessionId(), force: true }),
      });
      renderAll(data);
      setBusy(false, "Крок завершено");
    } catch (err) {
      setBusy(false, `Помилка: ${err.message}`);
    }
  });

  if (el.btnHabitat) {
    el.btnHabitat.addEventListener("click", async () => {
      try {
        setBusy(true, "Запуск Digital Habitat...");
        const data = await api("/api/brain/reset", {
          method: "POST",
          body: JSON.stringify({ session_id: activeSessionId(), mode: "habitat" }),
        });
        renderAll(data);
        setBusy(false, "Digital Habitat активний");
      } catch (err) {
        setBusy(false, `Помилка: ${err.message}`);
      }
    });
  }

  el.btnReset.addEventListener("click", async () => {
    try {
      setBusy(true, "Скидання мозку...");
      const data = await api("/api/brain/reset", {
        method: "POST",
        body: JSON.stringify({ session_id: activeSessionId() }),
      });
      renderAll(data);
      setBusy(false, "Скинуто");
    } catch (err) {
      setBusy(false, `Помилка: ${err.message}`);
    }
  });

  el.perceiveForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = el.perceiveInput.value.trim();
    if (!text) return;
    const kind = el.perceiveKind.value;
    try {
      setBusy(true, "Сприйняття...");
      const data = await api("/api/brain/perceive", {
        method: "POST",
        body: JSON.stringify({ session_id: activeSessionId(), text, kind }),
      });
      el.perceiveInput.value = "";
      renderAll(data);
      setBusy(false, "Оброблено");
    } catch (err) {
      setBusy(false, `Помилка: ${err.message}`);
    }
  });

  function connectSse() {
    const es = new EventSource("/api/stream/brain");
    es.onopen = () => {
      el.sseDot.classList.add("connected");
    };
    es.onerror = () => {
      el.sseDot.classList.remove("connected");
    };
    const handleEvent = (ev) => {
      try {
        const data = JSON.parse(ev.data);
        renderAll(data);
      } catch {
        refreshState();
      }
    };
    es.addEventListener("brain.tick", handleEvent);
    es.addEventListener("brain.reset", handleEvent);
    es.addEventListener("brain.heartbeat", handleEvent);
  }

  if (el.sessionSelect) {
    el.sessionSelect.addEventListener("change", () => {
      refreshState();
    });
  }

  loadSessions();
  refreshState();
  connectSse();
  setInterval(refreshState, 15000);
})();
