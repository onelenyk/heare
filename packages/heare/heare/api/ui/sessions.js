import { $, api, DEMO, el, on, tr } from "./core.js";

let session = "";
let sessionList = [];
let chatOpen = false;
let sessionOpen = false;
let dropArmed = 0;

let deps = {
  openSheet: () => {},
  aside: () => {},
  feedClear: () => {},
  feedEmpty: () => {},
  feedAppend: () => {},
  feedToEnd: () => {},
  turnMsg: () => el("div"),
  chipped: node => node,
  clearPending: () => {},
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
export function isChatOpen() { return chatOpen; }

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
  const box = $("chatrows");
  if (!box) return;
  box.replaceChildren(...sessionList.map(s => {
    const row = el("button", "chatrow" + (s.id === session ? " current" : ""));
    row.type = "button";
    row.setAttribute("role", "menuitem");
    const st = el("span", "ct");
    st.append(
      el("b", "", s.title || sessionName(s)),
      el("small", "", tr("replies: {n}", {n: s.turns || 0})),
    );
    row.append(st);
    if (s.unread) row.append(el("i", "undot"));
    if (s.id === session) row.append(el("span", "check", "✓"));
    row.onclick = () => { closeChatMenu(); switchSession(s.id); };
    return row;
  }));
}

export function openChatMenu() {
  chatOpen = true;
  drawChatRows();
  $("chatmenu").hidden = false;
  $("chatbtn").setAttribute("aria-expanded", "true");
}

export function closeChatMenu() {
  chatOpen = false;
  $("chatmenu").hidden = true;
  $("chatbtn").setAttribute("aria-expanded", "false");
}

export async function loadSessions() {
  const now = await api("sessions");
  const changed = now.active !== session;
  session = now.active;
  sessionList = now.items || [];
  $("sessionpick").replaceChildren(...sessionList.map(s => {
    const o = el("option", "", sessionName(s));
    o.value = s.id;
    return o;
  }));
  $("sessionpick").value = session;
  const active = sessionList.find(s => s.id === session);
  $("sesslabel").textContent = active ? sessionName(active) : "";
  setChatTitle();
  if (chatOpen) drawChatRows();
  if (sessionOpen) drawSessionRows();
  if (!changed) return;
  deps.clearPending();
  const turns = await api(`sessions/${session}/turns`);
  deps.feedClear();
  if (!turns.length) deps.feedEmpty();
  turns.forEach(t => deps.feedAppend(deps.chipped(deps.turnMsg(t), t.text, session, t.files)));
  deps.feedToEnd();
}

const sessionAct = (path, body) => api(path, body ? {method: "POST", body} : {method: "POST"})
  .catch(() => deps.aside(tr("Wait for the reply to end.")));

export async function switchSession(id) {
  if (DEMO) { deps.demoSession(id); drawSessionRows(); return; }
  await sessionAct(`sessions/${id}/open`);
  await loadSessions();
}

export async function newSession() {
  if (DEMO) return;
  await sessionAct("sessions");
  await loadSessions();
}

export function deleteSession(id, button) {
  if (DEMO) return;
  const now = Date.now();
  if (now - dropArmed > 3000) {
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
  const box = $("sessionrows");
  if (!box) return;
  const list = sessionList.length ? sessionList : [];
  box.replaceChildren(...list.map(s => {
    const row = el("div", "sessrow" + (s.id === session ? " current" : ""));
    const st = el("div", "st");
    st.append(
      el("b", "", s.title || sessionName(s)),
      el("small", "", tr("replies: {n}", {n: s.turns || 0}) + (s.unread ? ` · ${s.unread}` : "")),
    );
    const pencil = el("button", "del", "✎");
    pencil.type = "button";
    pencil.title = tr("Rename");
    pencil.onclick = ev => { ev.stopPropagation(); renameSession(row, s.id, s.title || ""); };
    const del = el("button", "del", "×");
    del.type = "button";
    del.title = tr("Delete");
    del.disabled = list.length < 2;
    del.onclick = ev => { ev.stopPropagation(); deleteSession(s.id, del); };
    row.append(st, pencil, del);
    row.onclick = () => switchSession(s.id);
    return row;
  }));
}

export function openSessions() {
  sessionOpen = true;
  deps.openSheet(tr("Sessions"), "sessions");
  drawSessionRows();
}

export function initSessions() {
  $("sessionpick").onchange = () => switchSession($("sessionpick").value);
  $("sessionnew").onclick = newSession;
  $("sessionname").onclick = () => {
    const row = $("sessionrows").querySelector(".sessrow.current");
    const s = sessionList.find(x => x.id === session);
    if (row && s) renameSession(row, s.id, s.title || "");
  };
  $("sessiondrop").onclick = () => {
    const row = $("sessionrows").querySelector(".sessrow.current .del:last-child");
    if (row) deleteSession(session, row);
  };
  $("newsession").onclick = newSession;
  on("sessions", () => { loadSessions().catch(() => {}); });
}
