import { $, LOCALE, api, el, toast, tr } from "./core.js";
import { renderMarkdown } from "./markdown.js";
import { framed } from "./panel.js";
import { PART_LABEL } from "./parts.js";
import { dockMeasure, togglePin } from "./pins.js";

let deps = {
  getSession: () => "",
  isPinned: () => false,
  dockRender: () => {},
  loadPins: () => {},
  loadSessions: () => Promise.resolve(),
  previewHide: () => {},
  PIN_TICO: {},
  turn: () => Promise.resolve(),
};

export function configureChat(next) {
  deps = {...deps, ...next};
}

// A changes card carries the run and the part that owns it. The action is
// the person's, so it goes straight to the part's own skill, never through
// the model's interpretation.
document.addEventListener("click", ev => {
  const button = ev.target.closest("[data-review]");
  if (!button) return;
  ev.preventDefault();
  const action = button.dataset.review;
  const part = button.dataset.part || "";
  const run = button.dataset.run || "";
  const task = button.dataset.task || "";
  if (!part) return;
  button.disabled = true;
  if (action === "rerun" && button.dataset.native) {
    if (!task) {
      button.disabled = false;
      toast(tr("No task to rerun."));
      return;
    }
    api("input", {method: "POST", body: {
      kind: "heard", channel: "screen", text: task, addressed: true,
    }}).then(() => {
      toast(tr("Rerun requested."));
      button.closest(".review-bar")?.remove();
    }).catch(why => { button.disabled = false; toast(String(why).slice(0, 140)); });
    return;
  }
  const name = action === "rerun" ? "code" : "review";
  const args = action === "rerun" ? {task, mode: "interrupt"} : {action, run};
  api("skills/call", {method: "POST", body: {part, name, args}})
    .then(answer => {
      const said = String((answer && answer.result) || "").trim();
      toast(said.length > 140 ? said.slice(0, 137) + "…" : said || tr("Done."));
      button.closest(".review-bar")?.remove();
    })
    .catch(why => {
      button.disabled = false;
      toast(String(why).slice(0, 140));
    });
});

document.addEventListener("click", ev => {
  const button = ev.target.closest("[data-copy], [data-copy-code]");
  if (!button) return;
  const code = button.hasAttribute("data-copy-code")
    ? button.closest(".artifact")?.querySelector(".codeview code")
    : button.closest(".md-codebox")?.querySelector("code");
  if (!code) return;
  const text = code.textContent || "";
  const done = () => {
    const old = button.textContent;
    button.textContent = tr("Copied");
    setTimeout(() => { button.textContent = old; }, 1200);
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done).catch(() => {});
  }
});

function copyText(text, button = null) {
  if (!navigator.clipboard || !navigator.clipboard.writeText) return;
  navigator.clipboard.writeText(text).then(() => {
    if (button) {
      const old = button.textContent;
      button.textContent = tr("Copied");
      setTimeout(() => { button.textContent = old; }, 1200);
    } else {
      toast(tr("Copied"));
    }
  }).catch(() => {});
}

function previousQuestion(node) {
  let before = node?.previousElementSibling;
  while (before) {
    if (before.classList.contains("msg") && before.classList.contains("me")) {
      return before.dataset.rawText || before.querySelector(".bubble")?.textContent || "";
    }
    before = before.previousElementSibling;
  }
  return "";
}

function msgIndexOf(node) {
  if (!node) return null;
  if (node.dataset.mn && /^\d+$/.test(node.dataset.mn)) return Number(node.dataset.mn);
  const mid = node.dataset.mid || "";
  const idx = mid.lastIndexOf("/");
  if (idx !== -1) {
    const tail = mid.slice(idx + 1);
    if (/^\d+$/.test(tail)) return Number(tail);
  }
  return null;
}

function msgTextOf(node) {
  if (!node) return "";
  return (node.dataset.rawText || node.querySelector(".bubble, .say")?.textContent || "").trim();
}

function retryMessage(node) {
  const text = previousQuestion(node);
  if (!text) { toast(tr("Nothing to retry.")); return; }
  api("message", {method: "POST", body: {text}}).catch(why => {
    toast(String(why).slice(0, 140));
  });
}

function quoteMessage(node) {
  const text = previousQuestion(node) || msgTextOf(node);
  const field = $("text");
  if (!text || !field) { toast(tr("Nothing to quote.")); return; }
  field.value = (field.value ? field.value + "\n" : "") +
    text.split("\n").map(line => "> " + line).join("\n") + "\n";
  field.focus();
}

function editMessage(node) {
  const content = node?.querySelector(".content");
  if (!content) return;
  const existing = content.querySelector(".msg-edit-wrap");
  if (existing) {
    existing.querySelector(".msg-edit-box")?.focus();
    return;
  }
  const bubble = content.querySelector(".bubble");
  const original = node.dataset.rawText || bubble?.textContent || "";
  if (bubble) bubble.hidden = true;

  const wrap = el("div", "msg-edit-wrap");
  const box = el("textarea", "msg-edit-box");
  box.value = original;
  box.rows = Math.min(8, Math.max(2, original.split("\n").length));
  box.setAttribute("aria-label", tr("Edit message"));

  const actions = el("div", "msg-edit-actions");
  const save = el("button", "btn primary msg-edit-save", tr("Save & resend"));
  save.type = "button";
  const cancel = el("button", "btn quiet msg-edit-cancel", tr("Cancel"));
  cancel.type = "button";

  const closeEditor = () => {
    wrap.remove();
    if (bubble) bubble.hidden = false;
  };

  const submitEdit = async () => {
    const nextText = box.value.trim();
    if (!nextText) { box.focus(); return; }
    const n = msgIndexOf(node);
    const active = deps.getSession();
    if (n === null || !active) { toast(tr("Cannot edit this message.")); return; }
    save.disabled = true;
    cancel.disabled = true;
    box.disabled = true;
    try {
      await api(`sessions/${encodeURIComponent(active)}/messages/${n}/edit`, {
        method: "POST",
        body: {text: nextText, resend: true},
      });
      await deps.loadSessions(true);
    } catch (why) {
      save.disabled = false;
      cancel.disabled = false;
      box.disabled = false;
      toast(String(why).slice(0, 140));
    }
  };

  cancel.onclick = closeEditor;
  save.onclick = submitEdit;
  box.onkeydown = ev => {
    if (ev.key === "Escape") { ev.preventDefault(); closeEditor(); }
    else if ((ev.metaKey || ev.ctrlKey) && ev.key === "Enter") { ev.preventDefault(); submitEdit(); }
  };

  actions.append(cancel, save);
  wrap.append(box, actions);
  content.append(wrap);
  box.focus();
  box.setSelectionRange(box.value.length, box.value.length);
}

async function deleteMessage(node) {
  const n = msgIndexOf(node);
  const active = deps.getSession();
  if (n === null || !active) { toast(tr("Cannot delete this message.")); return; }
  try {
    await api(`sessions/${encodeURIComponent(active)}/messages/${n}`, {method: "DELETE"});
    await deps.loadSessions(true);
  } catch (why) {
    toast(String(why).slice(0, 140));
  }
}

let msgMenuEl = null;
let msgMenuTarget = null;

function ensureMsgMenu() {
  if (msgMenuEl) return msgMenuEl;
  msgMenuEl = el("div", "msg-menu");
  msgMenuEl.setAttribute("role", "menu");
  msgMenuEl.hidden = true;
  document.body.append(msgMenuEl);
  return msgMenuEl;
}

export function closeMsgMenu() {
  if (msgMenuEl) msgMenuEl.hidden = true;
  if (msgMenuTarget) msgMenuTarget.classList.remove("menu-open");
  msgMenuTarget = null;
}

function openMsgMenu(node, anchor) {
  const menu = ensureMsgMenu();
  if (msgMenuTarget === node && !menu.hidden) {
    closeMsgMenu();
    return;
  }
  closeMsgMenu();
  msgMenuTarget = node;
  node.classList.add("menu-open");

  const isMe = node.classList.contains("me");
  const hasIndex = msgIndexOf(node) !== null;
  const addItem = (label, onClick, {cls = "", disabled = false} = {}) => {
    const b = el("button", cls);
    b.type = "button";
    b.setAttribute("role", "menuitem");
    b.textContent = label;
    b.disabled = disabled;
    b.onclick = ev => {
      ev.stopPropagation();
      closeMsgMenu();
      onClick();
    };
    menu.append(b);
  };

  menu.replaceChildren();
  if (isMe) {
    addItem(tr("Edit"), () => editMessage(node), {disabled: !hasIndex});
    addItem(tr("Copy"), () => copyText(msgTextOf(node)));
    addItem(tr("Select"), () => enterSelectMode(node));
  } else {
    addItem(tr("Copy"), () => copyText(msgTextOf(node)));
    addItem(tr("Retry"), () => retryMessage(node));
    addItem(tr("Quote"), () => quoteMessage(node));
    addItem(tr("Select"), () => enterSelectMode(node));
  }
  menu.append(el("div", "mm-sep"));
  addItem(tr("Delete"), () => deleteMessage(node), {cls: "danger", disabled: !hasIndex});

  menu.style.visibility = "hidden";
  menu.hidden = false;
  const ar = anchor.getBoundingClientRect();
  const mr = menu.getBoundingClientRect();
  const left = Math.max(8, Math.min(ar.right - mr.width, window.innerWidth - mr.width - 8));
  const preferTop = ar.bottom + 6;
  const top = preferTop + mr.height > window.innerHeight - 8
    ? Math.max(8, ar.top - mr.height - 6)
    : preferTop;
  menu.style.left = left + "px";
  menu.style.top = top + "px";
  menu.style.visibility = "";
}

function updateSelectBar() {
  const flow = $("flow");
  const count = flow ? flow.querySelectorAll(".msg.selected").length : 0;
  if ($("select-count")) $("select-count").textContent = tr("Selected: {n}", {n: count});
  if ($("select-copy")) $("select-copy").disabled = count === 0;
  if ($("select-delete")) $("select-delete").disabled = count === 0;
}

export function enterSelectMode(initialNode = null) {
  closeMsgMenu();
  document.body.classList.add("selecting");
  $("flow")?.querySelectorAll(".msg.selected").forEach(n => n.classList.remove("selected"));
  if (initialNode && !initialNode.classList.contains("step")) {
    initialNode.classList.add("selected");
  }
  if ($("select-bar")) $("select-bar").hidden = false;
  updateSelectBar();
}

export function exitSelectMode() {
  document.body.classList.remove("selecting");
  $("flow")?.querySelectorAll(".msg.selected").forEach(n => n.classList.remove("selected"));
  if ($("select-bar")) $("select-bar").hidden = true;
}

export function initChatActions() {
  document.addEventListener("pointerdown", ev => {
    if (!ev.target.closest(".msg-menu") && !ev.target.closest(".msg-more-btn")) {
      closeMsgMenu();
    }
  });
  document.addEventListener("keydown", ev => {
    if (ev.key !== "Escape") return;
    if (msgMenuEl && !msgMenuEl.hidden) closeMsgMenu();
    else if (document.body.classList.contains("selecting")) exitSelectMode();
  });
  $("flow")?.addEventListener("click", ev => {
    if (!document.body.classList.contains("selecting")) return;
    const msg = ev.target.closest(".msg");
    if (!msg || msg.classList.contains("step")) return;
    ev.preventDefault();
    ev.stopPropagation();
    msg.classList.toggle("selected");
    updateSelectBar();
  }, true);
  $("select-cancel")?.addEventListener("click", exitSelectMode);
  $("select-copy")?.addEventListener("click", () => {
    const selected = [...($("flow")?.querySelectorAll(".msg.selected") || [])];
    const joined = selected.map(msgTextOf).filter(Boolean).join("\n\n");
    if (joined) copyText(joined);
  });
  $("select-delete")?.addEventListener("click", async () => {
    const selected = [...($("flow")?.querySelectorAll(".msg.selected") || [])];
    const indices = selected.map(msgIndexOf).filter(n => n !== null);
    const active = deps.getSession();
    if (!indices.length || !active) return;
    const delBtn = $("select-delete");
    if (delBtn) delBtn.disabled = true;
    try {
      await api(`sessions/${encodeURIComponent(active)}/messages/delete`, {
        method: "POST",
        body: {indices},
      });
      exitSelectMode();
      await deps.loadSessions(true);
    } catch (why) {
      toast(String(why).slice(0, 140));
      updateSelectBar();
    }
  });
}

export const NOW = {idle: tr("waiting"), hearing: tr("listening to you"), thinking: tr("thinking"), speaking: tr("speaking")};
const VIA = {voice: tr("by voice"), text: tr("by text"), screen: ""};
export const WHY = {busy: tr("was busy"), "chose silence": tr("chose not to answer"), playing: tr("something is playing, and no one called it")};
let writing = null;
let replyBuffer = "";
let replyTimer = 0;

export function beginReply() {
  if (writing) return writing;
  replyBuffer = "";
  const node = msgEl({
    id: "", session_id: deps.getSession(), who: "it", kind: "text", text: "",
    time: clock(Date.now() / 1000), channel: "", thinking: "", steps: [], trace: [],
    html: "", artifact: null, wide: false,
  });
  node.classList.add("streaming");
  node.dataset.streaming = "1";
  writing = feedAppend(node);
  return writing;
}

export function appendReply(text) {
  if (!text) return;
  replyBuffer += String(text);
  if (!writing) beginReply();
  if (replyTimer) return;
  replyTimer = setTimeout(() => {
    replyTimer = 0;
    const body = writing && writing.querySelector(".say");
    if (!body) return;
    body.innerHTML = renderMarkdown(replyBuffer, {copyLabel: tr("Copy")}) +
      '<span class="stream-caret" aria-hidden="true"></span>';
    feedToEnd();
  }, 50);
}

export function endReply() {
  if (replyTimer) {
    clearTimeout(replyTimer);
    replyTimer = 0;
  }
  if (writing) writing.remove();
  replyBuffer = "";
  writing = null;
}

export function initDensity() {
  const button = $("density");
  if (!button) return;
  const apply = on => {
    document.body.classList.toggle("compact-work", on);
    button.setAttribute("aria-pressed", String(on));
  };
  apply(localStorage.getItem("heare.compactWork") === "1");
  button.addEventListener("click", () => {
    const next = !document.body.classList.contains("compact-work");
    localStorage.setItem("heare.compactWork", next ? "1" : "0");
    apply(next);
  });
}

export function clearPending() { pending = []; showPending(); }
const activity = {what: "", at: 0};
export function noteActivity(what) {
  if (!what) return;
  activity.what = String(what);
  activity.at = Date.now();
  drawLast();
}
export function drawLast() {
  const el = $("lasttext");
  if (!el) return;
  if (!activity.what) {
    el.textContent = tr("last") + " · " + ($("up") ? $("up").textContent : "");
    return;
  }
  const mins = Math.max(0, Math.round((Date.now() - activity.at) / 60000));
  const when = mins < 1 ? tr("now") : tr("{m} min", {m: mins});
  el.textContent = tr("last") + " · " + activity.what + " · " + when;
}
let aloud = localStorage.getItem("heare.aloud") === "1", webPid = null;
const speeds = [];
const stepLog = new Map();   // task id -> {request, steps: [{executor, step}, …]}

/* ── the conversation ── */
function nearBottom() {
  const f = $("feed");
  if (!f) return true;
  return f.scrollHeight - f.scrollTop - f.clientHeight < 120;
}
export function feedAppend(node) {
  const stick = nearBottom();
  const empty = $("flow").querySelector(".feed-empty");
  if (empty) empty.remove();
  const hold = $("hold");
  if (hold && hold.parentNode === $("flow")) $("flow").insertBefore(node, hold);
  else $("flow").append(node);
  if (stick) feedToEnd(true);
  return node;
}
export function feedToEnd(force = false) {
  const f = $("feed");
  if (!f) return;
  if (!force && !nearBottom()) return;
  f.scrollTop = f.scrollHeight;
}
export function feedClear() {
  const hold = $("hold");
  $("flow").replaceChildren();
  if (hold) $("flow").append(hold);
}
export function feedEmpty() {
  const box = el("div", "feed-empty");
  const face = el("div", "emptyface");
  if ($("face")) face.innerHTML = $("face").outerHTML.replace(' id="face"', "").replace('class="face', 'class="face');
  const svg = face.querySelector("svg");
  if (svg) svg.setAttribute("class", $("face") ? ($("face").getAttribute("class") || "face") : "face");
  box.append(face, el("b", "", tr("Nothing here yet")), el("span", "", tr("Say something, or ask for a screen.")));
  feedAppend(box);
}
let pinState = { trail: [], shelf: [], all: [] };
export const clock = at => {
  if (!at) return "";
  try { return new Date(at * 1000).toLocaleTimeString(LOCALE, {hour: "2-digit", minute: "2-digit"}); }
  catch { return ""; }
};
export const escapeHtml = text => String(text ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
export function onMessage(e) {
  if (e.session_id !== deps.getSession()) return;
  if (e.op === "add" && e.message) {
    const hasTrace = (e.message.trace && e.message.trace.length) || e.message.thinking || (e.message.steps && e.message.steps.length);
    if (hasTrace && liveStack) {
      liveStack.remove();
      liveStack = null;
    } else {
      finishTrace();
    }
    if (writing) endReply();
    feedAppend(chipped(turnMsg(e.message), e.message.text, e.session_id, e.message.files || []));
    return;
  }
  const node = e.id ? $("flow").querySelector(`[data-mid="${e.id}"]`) : null;
  if (!node) return;
  if (e.op === "withdraw" || (e.patch && e.patch.status === "withdrawn")) { node.remove(); return; }
  if (e.patch && "width" in e.patch) node.classList.toggle("wide", e.patch.width === "w");
}
export function turnMsg(t) {
  return msgEl({
    id: t.id, n: t.n, session_id: t.session_id, who: t.role === "user" ? "me" : "it",
    time: clock(t.at), kind: t.kind, artifact: t.artifact, text: t.text,
    channel: t.channel || "", thinking: t.thinking || "", steps: t.steps || [], trace: t.trace || [],
    html: t.kind === "html" && t.html ? t.html : "",
    wide: t.width === "w",
  });
}

/* What a message is, drawn by its kind: a card, a link, a file — the
   sketch's shapes, so a reply reads the same in the demo and in life. */
const PIN_SVG = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 3h6l-.8 5.1 3.3 3.2V13H6.5v-1.7l3.3-3.2L9 3Z"/><path d="M12 13v8"/></svg>`;
const LABELS = {
  weather: () => tr("Weather"), table: () => tr("Table"), game: () => tr("3D"),
  card: () => tr("Card"), canvas: () => tr("Card"), app: () => tr("App"),
};
const labelOf = a => (LABELS[a.label] ? LABELS[a.label]() : (a.label ? String(a.label) : tr("Card")));
function artHead(label, title) {
  return `<div class="art-head"><span>${escapeHtml(label)}</span>${title ? `<b>${escapeHtml(title)}</b>` : ""}</div>`;
}
function fileUrl(m) {
  const a = m.artifact || {};
  if (m.src) return m.src;
  return m.session_id && a.file
    ? `/api/sessions/${encodeURIComponent(m.session_id)}/files/${encodeURIComponent(a.file)}`
    : "";
}
function waveBars() {
  return Array.from({length: 64}, (_, i) => {
    const h = 5 + Math.round(Math.abs(Math.sin(i * .71)) * 17 + Math.abs(Math.cos(i * .29)) * 6);
    return `<i style="--h:${h}px;--d:${(i % 9) * .05}s"></i>`;
  }).join("");
}
function audioCard(m, file) {
  const a = m.artifact || {};
  return `<div class="artifact audio">${artHead(tr("Audio"), m.title || a.title || a.name || "")}` +
    `<div class="art-body"><div class="aud"><button type="button" class="pcircle" data-audio aria-label="${tr("play")}">▶</button>` +
    `<div class="audmain"><div class="audtop"><b>${escapeHtml(m.title || a.title || a.name || tr("Audio"))}</b><small data-dur>—</small></div>` +
    `<div class="wave">${waveBars()}</div><div class="prog"><i></i></div></div>` +
    `<audio class="afile" preload="metadata" src="${escapeHtml(file)}"></audio></div></div></div>`;
}
function videoCard(m, file) {
  const a = m.artifact || {};
  return `<div class="artifact vid">${artHead(tr("Video"), m.title || a.title || a.name || "")}` +
    `<div class="poster">${m.poster ? `<img class="vfilm" src="${escapeHtml(m.poster)}" alt="">` : `<video preload="metadata" playsinline src="${escapeHtml(file)}"></video>`}` +
    `<button type="button" class="pcircle" data-video aria-label="${tr("play")}">▶</button>` +
    `<span class="vlabel">${escapeHtml(m.vlabel || a.name || m.title || "")}</span><span class="vtime" data-dur>${escapeHtml(m.vtime || "—")}</span>` +
    `<div class="vprog"><i></i></div></div></div>`;
}
function linkCard(a) {
  const title = a.title || a.url || "";
  const host = a.host || (() => { try { return new URL(a.url).hostname; } catch { return ""; } })();
  return `<div class="artifact">${artHead(tr("Link"))}` +
    `<a class="linkcard" href="${escapeHtml(a.url || "#")}" target="_blank" rel="noopener noreferrer">` +
    `<span class="licon">${escapeHtml(((/[0-9]/.test((host || "").trim()[0] || "") ? (title || "?").trim()[0] : (host || "").trim()[0]) || "?").toLowerCase())}</span>` +
    `<span class="lmain"><span class="ltitle">${escapeHtml(title)}</span><span class="lurl">${escapeHtml(host)}</span></span>` +
    `<span class="larr">↗</span></a></div>`;
}
function safeHref(url) {
  return /^\s*(javascript|data|vbscript):/i.test(String(url || "")) ? "#" : String(url || "");
}
function webCard(m, a) {
  const rawUrl = String(a.url || "");
  const url = safeHref(rawUrl);
  const host = a.host || (() => { try { return new URL(rawUrl).hostname; } catch { return ""; } })();
  const title = a.title || m.title || "";
  const heading = title && host && title !== host ? `${title} · ${host}` : (host || title || rawUrl);
  const badge = a.label ? labelOf(a) : "WEB";
  return `<div class="artifact"><div class="art-head"><span>${escapeHtml(badge)}</span>` +
    `<b>${escapeHtml(heading)}</b><span class="spacer"></span>` +
    `<button type="button" class="widebtn" data-web-reload title="Reload" aria-label="Reload">↻</button>` +
    `<a class="widebtn" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer" title="${tr("Open")}" aria-label="${tr("Open")}">↗</a>` +
    `<button type="button" class="widebtn" data-live-full title="${tr("full screen")}" aria-label="${tr("full screen")}">⤢</button></div>` +
    `<div class="art-body livebody"><div class="web-loading">…</div>` +
    `<iframe class="liveframe webframe" hidden sandbox="allow-scripts allow-same-origin allow-forms allow-popups" ` +
    `data-web-url="${escapeHtml(url)}" title="${escapeHtml(title || rawUrl)}" loading="lazy"></iframe></div></div>`;
}
function probeWebCards(root) {
  root.querySelectorAll("iframe.webframe[data-web-url]").forEach(frame => {
    const url = frame.dataset.webUrl || "";
    const body = frame.closest(".art-body");
    const showFrame = () => {
      if (!frame.isConnected) return;
      body?.querySelector(".web-loading")?.remove();
      frame.hidden = false;
      if (url && url !== "#") frame.src = url;
    };
    if (!/^https?:\/\//i.test(url)) { showFrame(); return; }
    api(`web/check?url=${encodeURIComponent(url)}`).then(res => {
      if (!frame.isConnected) return;
      if (res && res.embeddable === false) {
        if (!body) return;
        body.className = "art-body web-blocked";
        body.innerHTML = `<div class="web-blocked-title">${tr("This site cannot be opened inside another page")}</div>` +
          `<div class="web-blocked-reason">${escapeHtml(res.reason || "X-Frame-Options / CSP")}</div>` +
          `<a class="btn primary" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">↗ ${tr("Open in new tab")}</a>`;
        return;
      }
      showFrame();
    }).catch(showFrame);
  });
}
function codeCard(m, a) {
  const code = String(a.code || m.text || "");
  const lang = String(a.lang || a.label || "code").trim() || "code";
  const title = a.title || m.title || "code";
  const bodyHtml = lang.toLowerCase() === "diff"
    ? code.split("\n").map(line => {
      const esc = escapeHtml(line);
      if (line.startsWith("+") && !line.startsWith("+++")) return `<span class="diff-add">${esc}</span>`;
      if (line.startsWith("-") && !line.startsWith("---")) return `<span class="diff-del">${esc}</span>`;
      if (line.startsWith("@@")) return `<span class="diff-hunk">${esc}</span>`;
      return esc;
    }).join("\n")
    : escapeHtml(code);
  return `<div class="artifact"><div class="art-head"><span>${escapeHtml(lang.toUpperCase())}</span>` +
    `<b>${escapeHtml(title)}</b><span class="spacer"></span>` +
    `<button type="button" class="md-copy" data-copy-code>${tr("Copy")}</button>` +
    `<button type="button" class="widebtn" data-wide title="${tr("full width")}" aria-label="${tr("full width")}">⤢</button></div>` +
    `<div class="art-body codebody"><pre class="codeview"><code>${bodyHtml}</code></pre></div></div>`;
}
function imageCard(m, file) {
  const a = m.artifact || {};
  return `<figure class="artifact photo">${artHead(tr("Photo"), m.title || a.title || a.name || "")}` +
    `<div class="ph"><img src="${escapeHtml(file)}" alt="${escapeHtml(a.name || "")}" loading="lazy"></div>` +
    `${a.line || m.caption ? `<figcaption class="cap">${escapeHtml(a.line || m.caption || "")}</figcaption>` : ""}</figure>`;
}
function gameCard(m) {
  return `<div class="artifact game"><div class="art-head"><span>${tr("3D")}</span><b>${escapeHtml(m.title || tr("3D"))}</b>` +
    `<span class="spacer"></span><button type="button" class="widebtn" data-wide title="${tr("full width")}" aria-label="${tr("full width")}">⤢</button></div>` +
    `<div class="stage"><canvas></canvas><div class="gameover"><span class="glabel">${tr("a little game")}</span>` +
    `<button type="button" class="pcircle" data-play aria-label="${tr("play")}">▶</button>` +
    `<span class="glabel">${tr("mouse control")}</span></div></div>` +
    `<div class="gfoot"><i class="gdot"></i><span>WebGL · ${tr("pause off screen")}</span><span class="gright">${tr("state kept")}</span></div></div>`;
}
export function renderContent(m) {
  const a = m.artifact || {};
  const file = fileUrl(m);
  const lead = m.lead ? `<div class="say">${m.lead}</div>` : "";
  if (m.kind === "step") return `<div class="step"><i class="sdot"></i>${escapeHtml(m.text)}</div>`;
  if (m.kind === "ask") {
    return `<div class="ask"><div class="atitle"><i></i>${escapeHtml(m.title || tr("HANDS ASK FOR PERMISSION"))}</div>` +
      `<p>${escapeHtml(m.text)}</p><div class="acts"><button type="button" class="btn primary" data-ask="yes">${tr("Allow")}</button>` +
      `<button type="button" class="btn" data-ask="no">${tr("Not now")}</button></div></div>`;
  }
  if (m.kind === "link" && a.url) return lead + linkCard(a);
  if (m.kind === "web" && a.url) return lead + webCard(m, a);
  if (m.kind === "code") return lead + codeCard(m, a);
  if (m.kind === "image" && file) return lead + imageCard(m, file);
  if (m.kind === "audio" && file) return lead + audioCard(m, file);
  if (m.kind === "video" && file) return lead + videoCard(m, file);
  if (m.kind === "game") return lead + gameCard(m);
  if (m.kind === "html") {
    const rawHtml = m.html || "";
    const live = /<script[\s>/]|<style[\s>/]|<iframe[\s>/]|<object[\s>/]|<embed[\s>/]|<svg[\s>/]|<math[\s>/]|\bon[a-z]+\s*=/i.test(rawHtml);
    let html = rawHtml;
    let title = m.title || a.title || "";
    const found = html.match(/^\s*<h([23])[^>]*>([\s\S]*?)<\/h\1>\s*/i);
    if (found) {
      if (!title) title = found[2].replace(/<[^>]+>/g, "").trim();
      html = html.slice(found[0].length);
    }
    const inner = live
      ? `<div class="art-body livebody"><iframe class="liveframe" sandbox="allow-scripts" title="${escapeHtml(title)}" ` +
        `srcdoc="${escapeHtml(framed(html, "m-" + String(m.id || "live").replace(/[^a-z0-9_-]+/gi, "-")))}"></iframe></div>`
      : `<div class="art-body">${sanitizeHtml(html)}</div>`;
    const head = live
      ? `<div class="art-head"><span>${escapeHtml(labelOf(a))}</span><b>${escapeHtml(title)}</b><span class="spacer"></span>` +
        `<button type="button" class="widebtn" data-live-full title="${tr("full screen")}" aria-label="${tr("full screen")}">⤢</button></div>`
      : artHead(labelOf(a), title);
    return lead + `<div class="artifact">${head}${inner}</div>`;
  }
  if (m.who === "me") return `<div class="bubble">${escapeHtml(m.text || "")}</div>`;
  return `<div class="say">${m.html || renderMarkdown(m.text || "", {copyLabel: tr("Copy")})}</div>`;
}
const MORE_SVG = `<svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><circle cx="3.5" cy="8" r="1.3"/><circle cx="8" cy="8" r="1.3"/><circle cx="12.5" cy="8" r="1.3"/></svg>`;
function moreButton(wrap) {
  const b = el("button", "msg-more-btn");
  b.type = "button";
  b.title = tr("More actions");
  b.setAttribute("aria-label", tr("More actions"));
  b.innerHTML = MORE_SVG;
  b.onclick = ev => {
    ev.stopPropagation();
    openMsgMenu(wrap, b);
  };
  return b;
}
function pinButton(m) {
  const b = el("button", "pinbtn" + (deps.isPinned(m.id) ? " on" : ""));
  b.type = "button"; b.title = tr("Pin"); b.setAttribute("aria-label", tr("Pin"));
  b.innerHTML = PIN_SVG;
  b.onclick = () => togglePin(m.id);
  return b;
}
function sourceLabel(ch) {
  if (!ch) return "";
  if (ch === "voice") return "🎙 " + tr("Voice");
  if (ch === "screen" || ch === "web") return "🌐 " + tr("Page");
  if (ch === "text" || ch === "chat") return "⌨️ " + tr("Chat");
  if (ch === "telegram") return "✈️ Telegram";
  return PART_LABEL[ch] || ch;
}
function thinkSummaryEl(text, label = tr("thinking")) {
  const sum = el("summary", "");
  sum.append(el("span", "think-lbl", label));
  const clean = String(text || "").replace(/\s+/g, " ").trim();
  if (clean) {
    const cut = clean.length > 56 ? clean.slice(0, 56).trimEnd() + "…" : clean;
    sum.append(el("span", "think-preview", cut));
  }
  return sum;
}
function toolRowEl(s, pending = false) {
  const row = el("div", "tool-row");
  const a = s.arguments || {};
  const words = a.query || a.text || a.task || a.url || a.target || (a.part && a.skill ? `${a.part}.${a.skill}` : "") || "";
  const argText = words ? quoted(words).trim() : "";
  row.append(
    el("span", "tool-ico", "⚙"),
    el("span", "tool-name", s.name || ""),
    el("span", "tool-arg", argText),
    el("span", "tool-ok", pending ? "…" : "✓"),
  );
  return row;
}
function toolName(name) {
  const text = String(name || "tool");
  return (text.split("__").pop() || text).replace(/_/g, " ");
}

function toolArg(s) {
  const a = s.arguments || {};
  const raw = a.command || a.path || a.query || a.text || a.task || a.url || a.target ||
    (a.part && a.skill ? `${a.part}.${a.skill}` : "") || "";
  const text = String(raw).replace(/\s+/g, " ").trim();
  return text.length > 64 ? text.slice(0, 61).trimEnd() + "…" : text;
}

function formatMs(ms) {
  const value = Number(ms);
  if (!Number.isFinite(value) || value <= 0) return "";
  if (value < 1000) return `${Math.round(value)}ms`;
  const seconds = value / 1000;
  return seconds < 10 ? `${seconds.toFixed(1)}s` : `${Math.round(seconds)}s`;
}

function traceOf(m) {
  if (Array.isArray(m.trace) && m.trace.length) return m.trace;
  const items = [];
  if (m.thinking) items.push({kind: "thinking", text: m.thinking});
  for (const step of (m.steps || [])) items.push({kind: "tool", ...step});
  return items;
}

function workLabel(items) {
  const tools = items.filter(item => item.kind === "tool");
  const timed = items.filter(item => Number.isFinite(Number(item.at)));
  let duration = "";
  if (timed.length) {
    const first = Math.min(...timed.map(item => Number(item.at)));
    const lastItem = timed[timed.length - 1];
    const end = Number(lastItem.at) + (Number(lastItem.ms) || 0) / 1000;
    duration = formatMs((end - first) * 1000);
  }
  if (!duration) {
    duration = tools.reduce((sum, item) => sum + (Number(item.ms) || 0), 0)
      ? formatMs(tools.reduce((sum, item) => sum + (Number(item.ms) || 0), 0))
      : "";
  }
  const label = duration ? tr("worked for {s}", {s: duration}) : tr("thinking");
  if (!tools.length) return label;
  const word = tools.length === 1 ? tr("step") : tr("steps");
  return `${label} · ${tools.length} ${word}`;
}

function diffEl(text) {
  const pre = el("pre", "tool-diff");
  for (const line of String(text || "").split("\n")) {
    const cls = line.startsWith("+") && !line.startsWith("+++") ? "add" :
      line.startsWith("-") && !line.startsWith("---") ? "del" :
      line.startsWith("@@") ? "hunk" : "ctx";
    pre.append(el("span", "diff-" + cls, line + "\n"));
  }
  return pre;
}

function toolCardEl(s) {
  const card = el("details", "tool-card" + (s.ok === false ? " failed" : ""));
  const head = el("summary", "tool-card-head");
  const arg = toolArg(s);
  head.append(
    el("span", "tool-ico", "⚙"),
    el("span", "tool-name", toolName(s.name)),
  );
  if (arg) head.append(el("span", "tool-arg", arg));
  head.append(el("span", "tool-state", s.ok === false ? "✕" : (s.result === undefined ? "·" : "✓")));
  const ms = formatMs(s.ms);
  if (ms) head.append(el("span", "tool-ms", ms));
  if (s.exit_code !== undefined && s.exit_code !== null) head.append(el("span", "tool-ms", `exit ${s.exit_code}`));
  card.append(head);
  const body = el("div", "tool-card-body");
  if (s.arguments && Object.keys(s.arguments).length) {
    const args = el("pre", "tool-args");
    args.textContent = JSON.stringify(s.arguments, null, 2);
    body.append(args);
  }
  if (s.result !== undefined && String(s.result).trim()) {
    const text = String(s.result);
    body.append(/^(?:diff --git|@@ )/m.test(text) ? diffEl(text) : el("pre", "tool-result", text));
  }
  if (body.childElementCount) card.append(body);
  return card;
}

function traceEl(m) {
  const items = traceOf(m);
  if (!items.length) return null;
  const log = el("details", "worklog");
  const head = el("summary", "worklog-head");
  head.append(el("span", "worklog-label", workLabel(items)));
  log.append(head);
  const body = el("div", "worklog-body");
  for (const item of items) {
    if (item.kind === "thinking" && item.text) {
      const det = el("details", "think-pill trace-think");
      det.append(thinkSummaryEl(item.text, tr("thought")), el("pre", "think-pre", item.text.trim()));
      body.append(det);
    } else if (item.kind === "tool") {
      body.append(toolCardEl(item));
    }
  }
  if (body.childElementCount) log.append(body);
  return log;
}

export function msgEl(m) {
  const wrap = el("div", "msg " + (m.who === "me" ? "me" : "it") + (m.wide ? " wide" : "") + (deps.isPinned(m.id) ? " pinned" : ""));
  wrap.dataset.mid = m.id || "";
  if (m.n != null) wrap.dataset.mn = String(m.n);
  wrap.dataset.rawText = m.text || "";
  if (m.kind === "step") { wrap.innerHTML = renderContent(m); return wrap; }
  const check = el("span", "msg-check");
  check.setAttribute("aria-hidden", "true");
  const meta = el("div", "meta");
  if (m.who !== "me") {
    const avatar = el("span", "avatar");
    avatar.innerHTML = $("face").outerHTML.replace(' id="face"', "").replace('class="face', 'class="face');
    const svg = avatar.querySelector("svg");
    if (svg) svg.setAttribute("class", "face");
    meta.append(avatar);
  }
  meta.append(el("b", "", m.who === "me" ? tr("you") : tr("Doka")));
  const src = sourceLabel(m.channel);
  if (src) {
    const tag = el("span", "src-tag", src);
    tag.dataset.ch = m.channel;
    meta.append(tag);
  }
  meta.append(el("time", "", m.time || ""));
  meta.append(el("span", "pinstate", tr("pinned")));
  if (m.id && m.kind !== "ask") meta.append(pinButton(m));
  meta.append(moreButton(wrap));
  if (m.wide) {
    const w = el("button", "widebtn", "⤢"); w.type = "button"; w.title = tr("full width");
    w.onclick = () => { wrap.classList.toggle("wide"); dockMeasure(); };
    meta.append(w);
  }
  const content = el("div", "content");
  const trace = traceEl(m);
  if (trace) content.append(trace);
  const body = el("div", "");
  body.innerHTML = renderContent(m);
  while (body.firstChild) content.append(body.firstChild);
  probeWebCards(content);
  wrap.append(check, meta, content);
  return wrap;
}



/* The players are the sketch's; the media behind them is the real one. */
let liveStack = null;
export function ensureStack() {
  if (!liveStack) liveStack = feedAppend(el("div", "o2-stack live"));
  return liveStack;
}
export function appendThinking(text) {
  if (!text) return;
  const stack = ensureStack();
  let det = stack.lastElementChild;
  if (!det || !det.classList.contains("think-pill")) {
    stack.querySelectorAll(".think-pill").forEach(d => { d.open = false; });
    det = el("details", "think-pill");
    det.open = true;
    det.append(thinkSummaryEl(""), el("pre", "think-pre", ""));
    stack.append(det);
  }
  const pre = det.querySelector(".think-pre");
  if (pre) {
    pre.textContent += text;
    const oldSum = det.querySelector("summary");
    if (oldSum) oldSum.replaceWith(thinkSummaryEl(pre.textContent));
  }
  feedToEnd();
}
export function finishTrace() {
  if (!liveStack) return;
  liveStack.classList.remove("live");
  liveStack.querySelectorAll(".think-pill").forEach(d => { d.open = false; });
  liveStack.querySelectorAll(".tool-ok").forEach(el => { el.textContent = "✓"; });
  liveStack = null;
}
export function line(text, who, via) {
  const e = el("div", "line " + who, text);
  if (VIA[via]) e.append(el("span", "via", VIA[via]));
  return feedAppend(e);
}
export const aside = text => feedAppend(el("div", "aside", text));
const LOOK = {
  recall: tr("looking in memory"),
  session_search: tr("searching past sessions"),
  memory: tr("updating memory"),
  skills: tr("reading local skills"),
  web_search: tr("searching the web"),
  web_fetch: tr("reading a web page"),
  read_body: tr("looking at a part"),
  cron: tr("managing scheduled jobs"),
};
const quoted = text => {
  const t = String(text ?? "").trim();
  if (!t) return "";
  const cut = t.length > 40 ? t.slice(0, 40).trimEnd() + "…" : t;
  return ` «${cut}»`;
};
export const step = e => {
  const stack = ensureStack();
  stack.querySelectorAll(".think-pill").forEach(d => { d.open = false; });
  stack.querySelectorAll(".tool-ok").forEach(el => { el.textContent = "✓"; });
  stack.append(toolRowEl(e, true));
  feedToEnd();
};

export let pending = [];
export function getPending() { return pending; }
const LINK = /https?:\/\/[^\s«»"<>]+/g;
function trimUrl(url) {
  let u = url;
  while (u.length) {
    if (/[.,;:!?]$/.test(u)) { u = u.slice(0, -1); continue; }
    if (u.endsWith(")") && (u.match(/\)/g) || []).length > (u.match(/\(/g) || []).length) {
      u = u.slice(0, -1); continue;
    }
    break;
  }
  return u;
}
function sanitizeHtml(html) {
  const tpl = document.createElement("template");
  tpl.innerHTML = html;
  tpl.content.querySelectorAll("script,style,iframe,object,embed,svg,math,link,meta,base,form").forEach(n => n.remove());
  tpl.content.querySelectorAll("*").forEach(n => {
    for (const attr of [...n.attributes]) {
      const k = attr.name.toLowerCase();
      if (k.startsWith("on") || k === "srcdoc") n.removeAttribute(attr.name);
      else if (["href", "src", "action", "formaction"].includes(k) && /^\s*(javascript|vbscript|data):/i.test(attr.value)) {
        n.removeAttribute(attr.name);
      }
    }
  });
  return tpl.innerHTML;
}
const ICONS = {image: "▣", text: "▤", file: "▢"};
export function fileChip(owner, f) {
  const chip = el("a", "chip");
  chip.href = `/api/sessions/${owner}/files/${f.id}`; chip.target = "_blank"; chip.rel = "noopener";
  chip.append(el("span", "", `${ICONS[f.kind] || ICONS.file} ${f.name}`));
  return chip;
}
export function linkChip(url) {
  const chip = el("a", "chip"); let host = url;
  try { host = new URL(url).hostname; } catch { /* shown as written */ }
  chip.href = url; chip.target = "_blank"; chip.rel = "noopener noreferrer";
  chip.append(el("span", "", `↗ ${host}`));
  return chip;
}
export function chipped(node, text, owner, files) {
  const links = (text.match(LINK) || []).map(trimUrl).filter(u => { try { return ["http:", "https:"].includes(new URL(u).protocol); } catch { return false; } });
  if (!links.length && !(files || []).length) return node;
  const row = el("div", "chips");
  (files || []).forEach(f => row.append(fileChip(owner, f)));
  links.forEach(u => row.append(linkChip(u)));
  node.append(row);
  return node;
}
export function showPending() {
  $("chips").replaceChildren(...pending.map(f => {
    const chip = fileChip(deps.getSession(), f), off = el("button", "", "✕");
    off.type = "button";
    off.onclick = e => { e.preventDefault(); pending = pending.filter(p => p !== f); showPending(); };
    chip.append(off);
    return chip;
  }));
}

export function initSlashMenu() {
  const input = $("text"), menu = $("slash-menu");
  if (!input || !menu) return;
  let cached = null, fetchedAt = 0, active = 0, visible = [];

  const close = () => {
    menu.hidden = true;
    menu.replaceChildren();
    visible = [];
    active = 0;
  };
  const pick = item => {
    if (!item) return;
    input.value = `/${item.name} `;
    close();
    input.focus();
  };
  const paint = () => {
    if (!visible.length) { close(); return; }
    if (active < 0) active = visible.length - 1;
    if (active >= visible.length) active = 0;
    menu.replaceChildren(...visible.map((item, idx) => {
      const btn = el("button", "slash-item" + (idx === active ? " on" : ""));
      btn.type = "button";
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", idx === active ? "true" : "false");
      btn.append(el("span", "slash-name", "/" + item.name));
      if (item.description) btn.append(el("span", "slash-desc", item.description));
      btn.onmousedown = ev => { ev.preventDefault(); pick(item); };
      return btn;
    }));
    menu.hidden = false;
  };
  const loadSkills = () => {
    const now = Date.now();
    if (cached && now - fetchedAt < 5000) return Promise.resolve(cached);
    return api("skills").then(d => {
      const list = Array.isArray(d && d.skills) ? d.skills : [];
      cached = list;
      fetchedAt = Date.now();
      return list;
    }).catch(() => cached || []);
  };
  const refreshMenu = () => {
    const m = /^\/([a-z0-9_-]*)$/i.exec(input.value);
    if (!m) { close(); return; }
    const q = m[1].toLowerCase();
    loadSkills().then(list => {
      const mNow = /^\/([a-z0-9_-]*)$/i.exec(input.value);
      if (!mNow) { close(); return; }
      const all = [
        {name: "learn", description: tr("Teach a new local skill from this conversation")},
        ...list,
      ];
      visible = all.filter(item => {
        const name = String(item.name || "").toLowerCase();
        const cat = String(item.category || "").toLowerCase();
        return !q || name.includes(q) || (cat && `${cat}/${name}`.includes(q));
      }).slice(0, 10);
      active = 0;
      paint();
    });
  };
  input.addEventListener("input", refreshMenu);
  input.addEventListener("keydown", ev => {
    if (menu.hidden || !visible.length) return;
    if (ev.key === "ArrowDown") { ev.preventDefault(); active += 1; paint(); }
    else if (ev.key === "ArrowUp") { ev.preventDefault(); active -= 1; paint(); }
    else if (ev.key === "Tab" || ev.key === "Enter") { ev.preventDefault(); pick(visible[active]); }
    else if (ev.key === "Escape") { ev.preventDefault(); close(); }
  });
  input.addEventListener("blur", () => { setTimeout(close, 120); });
  $("say").addEventListener("submit", close);
}

