import { $, DEMO, api, el, on, tr, twice } from "./core.js";

let session = "";
let sessionList = [];
let sessionOpen = false;
let showArchived = false;
let dropArmed = 0;
let menuTarget = null;
let renameTarget = null;

const PROJECTS = {
  heare: {label: () => "heare", color: "#9d7cff"},
  work: {label: () => tr("Work"), color: "#5ca9d6"},
  home: {label: () => tr("Home"), color: "#d98a6c"},
};

let deps = {
  openSheet: () => {},
  closeSheet: () => {},
  aside: () => {},
  feedClear: () => {},
  feedEmpty: () => {},
  feedAppend: () => {},
  feedToEnd: () => {},
  turnMsg: () => el("div"),
  chipped: node => node,
  clearPending: () => {},
  loadPins: () => {},
  previewHide: () => {},
  exitSelectMode: () => {},
  demoSession: () => {},
};

export function configureSessions(next) {
  deps = {...deps, ...next};
}

export function getSession() { return session; }
export function setSession(id) { session = id; }
export function getSessionList() { return sessionList; }
export function setSessionList(list) { sessionList = list; }
export function setSessionOpen(open) { sessionOpen = open; }

export function sessionName(s) {
  const name = s.title || (s.earlier ? tr("Earlier") : tr("New session"));
  return (s.unread ? `● ${s.unread} · ` : "") + name;
}

export function activeSession() {
  return sessionList.find(s => s.id === session) || null;
}

export function setChatTitle() {
  const active = activeSession();
  const label = (active && (active.title || sessionName(active))) || tr("New session");
  const title = $("chattitle");
  if (title) title.textContent = label;
  if ($("chatbtn")) $("chatbtn").title = tr("Chats") + ": " + label;
}

export function drawChatRows() {
  drawSessionRows();
}

function hideConvMenu() {
  const menu = $("conv-menu");
  if (menu) menu.hidden = true;
  const del = $("conv-act-delete");
  if (del) {
    del.dataset.armed = "";
    del.classList.remove("armed");
    del.textContent = tr("Delete");
  }
  dropArmed = 0;
  menuTarget = null;
}

function hideRenamePop() {
  const pop = $("ren-pop");
  if (pop) pop.hidden = true;
  renameTarget = null;
}

function showFlyout(s, row) {
  const fly = $("conv-fly");
  if (!fly || !row) return;
  const p = projectOf(s);
  const title = s.title || sessionName(s);
  fly.replaceChildren();
  if (p) fly.append(el("small", "", p.label()));
  fly.append(el("span", "", title));
  if (p) fly.style.setProperty("--pcol", p.color);
  else fly.style.removeProperty("--pcol");
  const r = row.getBoundingClientRect();
  fly.hidden = false;
  fly.style.left = (r.right + 10) + "px";
  fly.style.top = (r.top + r.height / 2) + "px";
}

function hideFlyout() {
  const fly = $("conv-fly");
  if (fly) fly.hidden = true;
}

function projectOf(s) {
  return PROJECTS[s.project] || null;
}

function renderProjDots(s) {
  const box = $("conv-projs");
  if (!box) return;
  box.replaceChildren(el("span", "", tr("Project")));
  const choices = [
    ...Object.entries(PROJECTS),
    ["", {label: () => tr("Other"), color: "#96909e"}],
  ];
  for (const [key, info] of choices) {
    const label = info.label();
    const b = el("button", "cm-pdot" + ((s.project || "") === key ? " on" : ""));
    b.type = "button";
    b.style.background = info.color;
    b.title = label;
    b.setAttribute("aria-label", label);
    b.onclick = async ev => {
      ev.stopPropagation();
      if (DEMO) { s.project = key; renderProjDots(s); drawSessionRows(); return; }
      await api(`sessions/${s.id}/meta`, {method: "POST", body: {project: key}});
      await loadSessions();
      const fresh = sessionList.find(x => x.id === s.id) || s;
      const freshRow = $("sessionrows")?.querySelector(`.conv-2line[data-sid="${s.id}"]`);
      if (menuTarget && freshRow) menuTarget = {s: fresh, row: freshRow};
      renderProjDots(fresh);
    };
    box.append(b);
  }
}

function showConvMenu(s, x, y, row) {
  const menu = $("conv-menu");
  if (!menu) return;
  hideFlyout();
  hideRenamePop();
  menuTarget = {s, row};
  dropArmed = 0;
  if ($("conv-menu-title")) $("conv-menu-title").textContent = s.title || sessionName(s);
  if ($("conv-act-pin")) $("conv-act-pin").textContent = s.pinned ? `☆ ${tr("Unpin")}` : `★ ${tr("Pin")}`;
  if ($("conv-act-archive")) $("conv-act-archive").textContent = s.archived ? `↩ ${tr("Unarchive")}` : `▣ ${tr("Archive")}`;
  const del = $("conv-act-delete");
  if (del) {
    del.dataset.armed = "";
    del.classList.remove("armed");
    del.textContent = tr("Delete");
    del.disabled = sessionList.filter(item => !item.archived).length < 2 && !s.archived;
  }
  renderProjDots(s);
  menu.hidden = false;
  menu.style.left = Math.max(8, Math.min(x, window.innerWidth - 204)) + "px";
  menu.style.top = Math.max(8, Math.min(y, window.innerHeight - 240)) + "px";
}

function openRenamePop(s, row) {
  const pop = $("ren-pop"), input = $("ren-input");
  const anchor = (row && row.isConnected ? row : $("sessionrows")?.querySelector(`.conv-2line[data-sid="${s.id}"]`));
  if (!pop || !input || !anchor) return;
  hideFlyout();
  renameTarget = s;
  const r = anchor.getBoundingClientRect();
  pop.hidden = false;
  pop.style.left = Math.max(8, Math.min(r.right + 10, window.innerWidth - 232)) + "px";
  pop.style.top = Math.max(8, Math.min(r.top, window.innerHeight - 64)) + "px";
  input.value = s.title || "";
  input.focus();
  input.select();
}

function makeSidebarRow(s) {
  const title = s.title || sessionName(s);
  const p = projectOf(s);
  const row = el("div", "conv-2line"
    + (s.id === session ? " on" : "")
    + (s.pinned ? " pinned" : "")
    + (s.archived ? " arch" : ""));
  row.dataset.sid = s.id;
  row.tabIndex = 0;
  row.setAttribute("role", "button");
  row.setAttribute("aria-label", title);
  if (p) row.style.setProperty("--pcol", p.color);

  const top = el("div", "conv-top");
  const monoText = ((p ? p.label()[0] : title[0]) || "H").toUpperCase();
  top.append(el("span", "conv-mono", monoText));
  if (s.unread) top.append(el("i", "conv-unread"));
  if (s.pinned) top.append(el("span", "conv-pin", "★"));

  const main = el("div", "conv-2line-main");
  main.append(el("b", "", title));

  const more = el("button", "conv-more");
  more.type = "button";
  more.title = tr("Options");
  more.setAttribute("aria-label", tr("Options"));
  more.innerHTML = '<svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><circle cx="3.5" cy="8" r="1.3"/><circle cx="8" cy="8" r="1.3"/><circle cx="12.5" cy="8" r="1.3"/></svg>';
  more.onclick = ev => {
    ev.stopPropagation();
    if (menuTarget && menuTarget.s.id === s.id && !$("conv-menu").hidden) {
      hideConvMenu();
    } else {
      const r = more.getBoundingClientRect();
      showConvMenu(s, r.right + 10, r.top, row);
    }
  };
  row.onmouseenter = () => showFlyout(s, row);
  row.onmouseleave = hideFlyout;
  row.onfocus = () => showFlyout(s, row);
  row.onblur = hideFlyout;
  row.oncontextmenu = ev => {
    ev.preventDefault();
    ev.stopPropagation();
    showConvMenu(s, ev.clientX + 6, ev.clientY, row);
  };
  row.onkeydown = ev => {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      switchSession(s.id);
    }
  };
  row.append(top, main, more);
  row.onclick = () => switchSession(s.id);
  return row;
}

function makeDialogRow(s) {
  const p = projectOf(s);
  const row = el("div", "sessrow" + (s.id === session ? " current" : ""));
  if (p) row.style.setProperty("--pcol", p.color);
  const st = el("div", "st");
  const titleLine = (s.pinned ? "★ " : "") + (s.title || sessionName(s));
  const sub = (p ? `${p.label()} · ` : "") + tr("replies: {n}", {n: s.turns || 0}) + (s.unread ? ` · ${s.unread}` : "");
  st.append(el("b", "", titleLine), el("small", "", sub));
  const pencil = el("button", "del", "✎");
  pencil.type = "button";
  pencil.title = tr("Rename");
  pencil.onclick = ev => { ev.stopPropagation(); renameSession(row, s.id, s.title || ""); };
  const del = el("button", "del", "×");
  del.type = "button";
  del.title = tr("Delete");
  del.disabled = sessionList.length < 2;
  del.onclick = ev => { ev.stopPropagation(); deleteSession(s.id, del); };
  row.append(st, pencil, del);
  row.onclick = () => {
    switchSession(s.id);
    if (sessionOpen) deps.closeSheet();
  };
  return row;
}

export async function loadSessions(force = false) {
  const now = await api("sessions");
  const changed = now.active !== session;
  session = now.active;
  sessionList = now.items || [];
  if ($("sessionpick")) {
    $("sessionpick").replaceChildren(...sessionList.map(s => {
      const o = el("option", "", sessionName(s));
      o.value = s.id;
      return o;
    }));
    $("sessionpick").value = session;
  }
  setChatTitle();
  drawSessionRows();
  if (!changed && !force) return;
  deps.exitSelectMode();
  deps.clearPending();
  const turns = await api(`sessions/${encodeURIComponent(session)}/turns`);
  deps.feedClear();
  if (!turns.length) deps.feedEmpty();
  turns.forEach(t => deps.feedAppend(deps.chipped(deps.turnMsg(t), t.text, session, t.files)));
  deps.feedToEnd(true);
  deps.previewHide();
  await deps.loadPins();
}

const sessionAct = (path, body) => api(path, body ? {method: "POST", body} : {method: "POST"})
  .catch(() => deps.aside(tr("Wait for the reply to end.")));

export async function switchSession(id) {
  hideConvMenu();
  deps.previewHide();
  if (DEMO) { deps.demoSession(id); drawSessionRows(); return; }
  await sessionAct(`sessions/${id}/open`);
  await loadSessions();
}

export async function newSession() {
  hideConvMenu();
  showArchived = false;
  if (DEMO) return;
  await sessionAct("sessions");
  await loadSessions();
  if (sessionOpen) deps.closeSheet();
}

export function deleteSession(id, button) {
  if (DEMO) return;
  const now = Date.now();
  if (button && now - dropArmed > 3000) {
    dropArmed = now;
    button.dataset.armed = "1";
    const was = button.textContent;
    button.textContent = "×?";
    button.title = tr("Sure?");
    setTimeout(() => {
      if (button.isConnected) {
        button.dataset.armed = "";
        button.textContent = was;
        button.title = tr("Delete");
      }
    }, 3000);
    return;
  }
  dropArmed = 0;
  api(`sessions/${id}`, {method: "DELETE"})
    .then(loadSessions)
    .catch(() => deps.aside(tr("Wait for the reply to end.")));
}

export function renameSession(row, id, title) {
  if (DEMO) return;
  const name = row.querySelector("b");
  if (!name) return;
  const field = el("input", "mrename");
  field.value = title;
  name.replaceWith(field);
  field.focus();
  field.select();
  let done = false;
  const save = async keep => {
    if (done) return;
    done = true;
    field.replaceWith(name);
    if (keep && field.value.trim() && field.value.trim() !== title) {
      await api(`sessions/${id}/rename`, {method: "POST", body: {title: field.value.trim()}});
      await loadSessions();
    }
  };
  field.onblur = () => save(true);
  field.onkeydown = ev => {
    if (ev.key === "Enter") field.blur();
    if (ev.key === "Escape") { done = true; field.replaceWith(name); }
  };
}

export function drawSessionRows() {
  const sidebarBox = $("sessionrows");
  const archBtn = $("arch-toggle");
  const archivedCount = sessionList.filter(s => s.archived).length;
  if (archBtn) {
    archBtn.hidden = !archivedCount && !showArchived;
    archBtn.classList.toggle("on", showArchived);
    archBtn.textContent = showArchived ? tr("Active") : tr("Archive ({n})", {n: archivedCount});
  }
  if (sidebarBox) {
    const visible = sessionList.filter(s => (showArchived ? s.archived : !s.archived));
    const ordered = [
      ...visible.filter(s => s.pinned),
      ...visible.filter(s => !s.pinned),
    ];
    const nodes = [];
    let sepAdded = false;
    const hasPinned = visible.some(s => s.pinned);
    const hasUnpinned = visible.some(s => !s.pinned);
    for (const s of ordered) {
      if (hasPinned && hasUnpinned && !s.pinned && !sepAdded) {
        sepAdded = true;
        nodes.push(el("div", "conv-sep"));
      }
      nodes.push(makeSidebarRow(s));
    }
    sidebarBox.replaceChildren(...nodes);
  }
  const dialogBox = $("sessions-dialog-rows");
  if (dialogBox) {
    dialogBox.replaceChildren(...sessionList.map(makeDialogRow));
  }
}

export function openSessions() {
  sessionOpen = true;
  deps.openSheet(tr("Chats"), "sessions");
  drawSessionRows();
}

export function initSessions() {
  if ($("sessionpick")) $("sessionpick").onchange = () => switchSession($("sessionpick").value);
  if ($("sessionnew")) $("sessionnew").onclick = newSession;
  if ($("sessionname")) {
    $("sessionname").onclick = () => {
      const row = $("sessionrows")?.querySelector(".conv-2line.on");
      const s = sessionList.find(x => x.id === session);
      if (row && s) renameSession(row, s.id, s.title || "");
    };
  }
  if ($("sessiondrop")) {
    $("sessiondrop").onclick = () => {
      if (sessionList.length > 1) deleteSession(session, null);
    };
  }
  if ($("conv-add")) $("conv-add").onclick = newSession;
  if ($("arch-toggle")) {
    $("arch-toggle").onclick = () => {
      showArchived = !showArchived;
      drawSessionRows();
    };
  }
  if ($("sessions-new")) $("sessions-new").onclick = newSession;
  if ($("hdr-new")) $("hdr-new").onclick = newSession;
  if ($("clear-chat")) {
    const clearBtn = $("clear-chat");
    twice(clearBtn, tr("Sure?"), async () => {
      deps.exitSelectMode();
      if (DEMO) {
        deps.feedClear();
        deps.feedEmpty();
        return;
      }
      if (!session) return;
      clearBtn.disabled = true;
      try {
        await api(`sessions/${encodeURIComponent(session)}/clear`, {method: "POST"});
        await loadSessions(true);
      } catch {
        deps.aside(tr("Wait for the reply to end."));
      } finally {
        clearBtn.disabled = false;
      }
    });
  }

  if ($("conv-act-pin")) {
    $("conv-act-pin").onclick = async () => {
      if (!menuTarget) return;
      const {s} = menuTarget;
      hideConvMenu();
      if (DEMO) { s.pinned = !s.pinned; drawSessionRows(); return; }
      await api(`sessions/${s.id}/meta`, {method: "POST", body: {pinned: !s.pinned}});
      await loadSessions();
    };
  }
  if ($("conv-act-archive")) {
    $("conv-act-archive").onclick = async () => {
      if (!menuTarget) return;
      const {s} = menuTarget;
      hideConvMenu();
      if (DEMO) { s.archived = !s.archived; drawSessionRows(); return; }
      await api(`sessions/${s.id}/meta`, {method: "POST", body: {archived: !s.archived}});
      await loadSessions();
    };
  }
  if ($("conv-act-rename")) {
    $("conv-act-rename").onclick = ev => {
      ev.stopPropagation();
      if (!menuTarget) return;
      const {s, row} = menuTarget;
      hideConvMenu();
      openRenamePop(s, row);
    };
  }
  const commitRename = async () => {
    const target = renameTarget;
    const input = $("ren-input");
    const next = input ? input.value.trim() : "";
    hideRenamePop();
    if (!target || !next || next === (target.title || "")) return;
    if (DEMO) { target.title = next; drawSessionRows(); return; }
    await api(`sessions/${target.id}/rename`, {method: "POST", body: {title: next}});
    await loadSessions();
  };
  if ($("ren-save")) $("ren-save").onclick = commitRename;
  if ($("ren-input")) {
    $("ren-input").onkeydown = ev => {
      if (ev.key === "Enter") commitRename();
      if (ev.key === "Escape") hideRenamePop();
    };
  }
  if ($("ren-pop")) $("ren-pop").onclick = ev => ev.stopPropagation();
  if ($("conv-menu")) $("conv-menu").onclick = ev => ev.stopPropagation();
  if ($("conv-act-delete")) {
    $("conv-act-delete").onclick = ev => {
      ev.stopPropagation();
      if (!menuTarget || sessionList.length < 2) { hideConvMenu(); return; }
      const delBtn = $("conv-act-delete");
      const {s} = menuTarget;
      if (delBtn.dataset.armed !== "1") {
        delBtn.dataset.armed = "1";
        delBtn.classList.add("armed");
        delBtn.textContent = `× ${tr("Sure?")}`;
        return;
      }
      deleteSession(s.id, null);
      hideConvMenu();
    };
  }
  document.addEventListener("keydown", ev => {
    if (ev.key === "Escape") { hideConvMenu(); hideRenamePop(); }
  });
  document.addEventListener("pointerdown", ev => {
    if (!ev.target.closest("#conv-menu") && !ev.target.closest(".conv-more")) hideConvMenu();
    if (!ev.target.closest("#ren-pop")) hideRenamePop();
  });
  on("sessions", () => { loadSessions().catch(() => {}); });
}
