(() => {
  "use strict";

  const el = {
    llmDot: document.getElementById("llm-dot"),
    badgeLlm: document.getElementById("badge-llm"),
    badgeWorkers: document.getElementById("badge-workers"),
    btnRefresh: document.getElementById("btn-refresh"),
    chatStatus: document.getElementById("chat-status"),
    chatLog: document.getElementById("chat-log"),
    chatForm: document.getElementById("chat-form"),
    chatInput: document.getElementById("chat-input"),
    btnSend: document.getElementById("btn-send"),
    boardCount: document.getElementById("board-count"),
    boardList: document.getElementById("board-list"),
    mindTabs: document.getElementById("mind-tabs"),
    mindView: document.getElementById("mind-view"),
    btnDelib: document.getElementById("btn-deliberate"),
    delibQ: document.getElementById("delib-q"),
    optA: document.getElementById("opt-a"),
    optB: document.getElementById("opt-b"),
    optC: document.getElementById("opt-c"),
    delibResult: document.getElementById("delib-result"),
  };

  let currentFile = "goal.md";
  let lastState = {};

  function esc(val) {
    return String(val ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;");
  }

  async function api(path, options = {}) {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    return data;
  }

  function render(state) {
    lastState = state;
    el.llmDot.classList.toggle("live", Boolean(state.llm_enabled));
    el.badgeLlm.textContent = state.llm_enabled ? "LLM Online" : "Offline";
    el.badgeLlm.className = `badge ${state.llm_enabled ? "ok" : ""}`;

    const w = Number(state.active_workers || 0);
    el.badgeWorkers.textContent = `${w} workers`;
    el.badgeWorkers.className = `badge ${w > 0 ? "accent" : ""}`;

    const chat = Array.isArray(state.chat) ? state.chat : [];
    if (!chat.length) {
      el.chatLog.innerHTML = `<div class="empty">Напиши повідомлення Master-у. Якщо потрібна робота, він кине <code>@worker</code> на дошку й відповість одразу.</div>`;
    } else {
      el.chatLog.innerHTML = chat
        .map((m) => `<div class="bubble ${esc(m.role)}">${esc(m.content)}</div>`)
        .join("");
      el.chatLog.scrollTop = el.chatLog.scrollHeight;
    }

    const board = Array.isArray(state.board) ? state.board : [];
    el.boardCount.textContent = String(board.length);
    el.boardList.innerHTML = board.length
      ? board
          .slice()
          .reverse()
          .map(
            (ev) =>
              `<div class="board-item"><span class="board-route">[${esc(ev.from)} → @${esc(ev.to)}]</span> ${esc(ev.text)}</div>`
          )
          .join("")
      : `<div class="empty">Поки тихо.</div>`;

    const mind = state.mind || {};
    el.mindView.textContent = mind[currentFile] || "";

    const delib = state.last_deliberation;
    if (delib) {
      const votes = Object.entries(delib.votes || {})
        .map(([role, v]) => {
          const veto = v.veto ? ` · <span class="veto-tag">VETO ${esc(v.veto)}</span>` : "";
          return `<div class="vote-row"><strong>${esc(role)}</strong>: ok=[${esc((v.approved || []).join(","))}], fav=${esc(v.favorite || "—")}${veto}<div class="muted">${esc(v.why)}</div></div>`;
        })
        .join("");
      const winTxt = delib.winner
        ? `Переможець: ${esc(delib.winner)} — ${esc((delib.options || {})[delib.winner] || "")}`
        : `Усі варіанти заветовані (${esc((delib.vetoed || []).join(", "))})`;
      el.delibResult.innerHTML = `<div class="winner-banner">${winTxt}</div>${votes}`;
    }
  }

  async function refresh() {
    try {
      const data = await api("/api/team/state");
      render(data);
    } catch (err) {
      el.chatStatus.textContent = err.message;
    }
  }

  el.mindTabs.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      currentFile = btn.dataset.file;
      el.mindTabs.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b === btn));
      const mind = lastState.mind || {};
      el.mindView.textContent = mind[currentFile] || "";
    });
  });

  el.chatForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = el.chatInput.value.trim();
    if (!text) return;
    el.chatInput.value = "";
    el.btnSend.disabled = true;
    el.chatStatus.textContent = "Master думає…";
    try {
      const data = await api("/api/team/chat", {
        method: "POST",
        body: JSON.stringify({ text }),
      });
      render(data);
      el.chatStatus.textContent = "Готово";
      setTimeout(refresh, 2500);
    } catch (err) {
      el.chatStatus.textContent = `Помилка: ${err.message}`;
    } finally {
      el.btnSend.disabled = false;
    }
  });

  el.btnDelib.addEventListener("click", async () => {
    el.btnDelib.disabled = true;
    el.chatStatus.textContent = "Команда голосує…";
    try {
      const data = await api("/api/team/deliberate", {
        method: "POST",
        body: JSON.stringify({
          question: el.delibQ.value.trim(),
          options: {
            A: el.optA.value.trim(),
            B: el.optB.value.trim(),
            C: el.optC.value.trim(),
          },
        }),
      });
      render(data);
      el.chatStatus.textContent = "Готово";
    } catch (err) {
      el.chatStatus.textContent = `Помилка: ${err.message}`;
    } finally {
      el.btnDelib.disabled = false;
    }
  });

  el.btnRefresh.addEventListener("click", refresh);
  refresh();
  setInterval(refresh, 4000);
})();
