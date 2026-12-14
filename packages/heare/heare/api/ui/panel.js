import { $, DEMO, LOCALE, api, el, toast, tr } from "./core.js";
import { typingIn } from "./parts.js";

let born = null;
export let state = null;
export let phase = "idle";
export let voice = null;
export let webPid = null;
export let askedAt = null;
export let askedHere = false;
export let aloud = localStorage.getItem("heare.aloud") === "1";
export const speeds = [];

export function setStateVars(next) {
  if ("state" in next) state = next.state;
  if ("phase" in next) phase = next.phase;
  if ("voice" in next) voice = next.voice;
  if ("webPid" in next) webPid = next.webPid;
  if ("askedAt" in next) askedAt = next.askedAt;
  if ("askedHere" in next) askedHere = next.askedHere;
}

const voiceOf = s => {
  const part = Object.values(s.bodies || {}).find(b => b.channel === "voice" && b.state === "approved");
  if (!part) return s.controls.voice || null;
  return {mic: true, speaker: true, ...(part.values || {})};
};

export const refresh = () => api("state").then(s => {
  if (born && s.session.started !== born) return location.reload();
  born = s.session.started;
  state = s;
  phase = s.phase;
  voice = voiceOf(s);
  show();
  vitals(s);
  deps.drawTopbar();
  tasks(s.tasks, s.permission, s.question, s.approval);
  deps.parts(s.bodies);
  heldNow();
  deps.mindSummary();
});

let deps = {
  NOW: {},
  getPending: () => [],
  clearPending: () => {},
  noteActivity: () => {},
  clock: () => "",
  drawTopbar: () => {},
  drawLast: () => {},
  parts: () => {},
  mindSummary: () => {},
  drawContext: () => {},
  dockMeasure: () => {},
  setUpdateState: () => {},
  openSheet: () => {},
  closeSheet: () => {},
  line: () => el("div"),
  aside: () => {},
  feedToEnd: () => {},
  setVoicePhase: () => {},
  startAgentSubtitles: () => {},
  syncAgentSubtitleChar: () => {},
  finishAgentSubtitles: () => {},
};

export function configurePanel(next) {
  deps = {...deps, ...next};
}

export function getState() { return state; }
export function getVoice() { return voice; }
export function getWebPid() { return webPid; }
export function getAloud() { return aloud; }

/* ── the panel ── */
export function show() {
  const off = voice && !voice.mic && !voice.speaker;
  const mood = off ? "off" : phase;
  deps.setVoicePhase(off ? "idle" : phase);
  const said = off ? tr("quiet")
    : phase === "thinking" ? tr("thinking")
    : phase === "speaking" ? tr("speaking")
    : voice && voice.mic ? tr("listening") : tr("quiet");
  $("face").setAttribute("class", "face " + mood);
  // The big face of the empty room is the same face: it hears, thinks and
  // speaks with the top one instead of breathing alone.
  for (const f of document.querySelectorAll(".feed-empty .emptyface .face"))
    f.setAttribute("class", "face " + mood);
  $("nowtext").textContent = said;
  const dot = $("dot");
  if (dot) dot.className = "livedot " + mood;
  $("you").classList.toggle("live", phase === "hearing" && !off);
  $("it").classList.toggle("live", phase === "thinking" || phase === "speaking");
}

let ctxSyncSeq = 0;
function setContextPill(used, limit) {
  const ctxEl = $("status-context");
  if (!ctxEl) return;
  if (!limit) { ctxEl.textContent = "—"; ctxEl.title = `${tr("Context")}: 0 / —`; ctxEl.classList.remove("warn"); return; }
  const pct = Math.min(999, Math.round(used / limit * 100));
  ctxEl.textContent = `${pct}%`;
  ctxEl.title = `${tr("Context")}: ${used} / ${limit}`;
  ctxEl.classList.toggle("warn", pct >= 90);
}
function syncContextHeader(fallbackUsed, limit) {
  if (DEMO) { setContextPill(fallbackUsed, limit); return; }
  const seq = ++ctxSyncSeq;
  api("context").then(now => {
    if (seq !== ctxSyncSeq || !now) return;
    const turns = now.turns || [];
    const last = turns[turns.length - 1];
    const used = last
      ? (last.messages || []).reduce((s, m) => s + Math.ceil(String(m.content ?? "").length / 4), 0)
      : 0;
    setContextPill(used, Number(now.limit || limit || 0));
  }).catch(() => setContextPill(fallbackUsed, limit));
}

export function vitals(s) {
  const m = s.model || {};
  if (m.name) { $("name").textContent = m.name; document.title = m.name + " · heare"; }
  const box = $("model"); box.replaceChildren();
  if (m.error) box.append(el("b", "bad", tr("no key for any model")));
  else {
    box.append(el("b", "", m.provider || "?"), document.createTextNode(" · " + (m.model || "?")));
    if (m.fallback) box.append(el("div", "warn", tr("{wanted} is chosen, but it has no key", {wanted: m.wanted})));
  }
  const hands = s.parts.executors.filter(n => n !== "screens");
  $("hands").replaceChildren(hands.length ? el("b", "ok", hands.join(" · ")) : el("span", "warn", tr("no agents found")));
  const around = s.around || {}, playing = around.playing || [];
  const near = [];
  if (around.app) near.push(around.app);
  near.push(playing.length ? tr("playing: {what}", {what: playing.join(", ")}) : tr("quiet"));
  near.push(around.present === false ? tr("not here") : tr("you are here"));
  $("around").replaceChildren(el("span", playing.length ? "warn" : "", near.join(" · ")));
  const t = s.session, mins = Math.round((Date.now() / 1000 - t.started) / 60);
  const up = mins < 1 ? tr("just started") : mins < 60 ? tr("{m} min", {m: mins}) : tr("{h} h {m} min", {h: Math.floor(mins / 60), m: mins % 60});
  const run = s.running || {};
  $("up").textContent = run.version ? `${up} · v${run.version}` : up;
  drawUpdate(s.update);
  $("up").title = run.commit ? tr("commit {c}", {c: run.commit}) : "";
  $("session").textContent = tr("replies: {n}", {n: t.turns});
  const ctx = s.context || {}, used = Number(ctx.tokens || 0), limit = Math.max(0, Number(ctx.limit || 0));
  syncContextHeader(used, limit);
  const costEl = $("status-cost");
  if (costEl) {
    const cost = Number(t.cost_usd || 0), unpriced = Number(t.unpriced || 0);
    costEl.textContent = `$${cost.toFixed(4)}${unpriced ? " · ?" : ""}`;
    costEl.title = unpriced ? tr("{n} unpriced replies", {n: unpriced}) : "$";
  }
}

/* ── a newer heare ── */
const UPDATE_SAYS = {
  downloading: u => tr("downloading heare {v}…", {v: u.latest || ""}),
  backing_up: () => tr("backing up memory before the update…"),
  installing: u => tr("installing heare {v} — it will restart now", {v: u.version || u.latest || ""}),
  updated: u => u.previous ? tr("updated from {old} to {new}", {old: u.previous, new: u.current}) : tr("updated to {new}", {new: u.current}),
};
/* Every part of a machine is released together, so a machine is one line.
   A machine paired with its own key can be told to take the new version;
   it fetches and checks it itself. */
const MACHINE_SAYS = {
  asked: () => tr("asked to update"),
  taking: m => (m.progress && m.progress.total)
    ? tr("updating… {pct}%", {pct: Math.min(100, Math.round(100 * m.progress.received / m.progress.total))})
    : tr("updating…"),
  failed: m => tr("could not update: {why}", {why: m.error || ""}),
};
function machinesBehind(u) {
  const hosts = new Map();
  // The brain's own machine, where no app swaps it: its keeper takes it.
  const brain = state && state.running && state.running.version;
  if (brain && brain !== u.latest && !u.can_install) {
    hosts.set(tr("the brain"), {versions: new Set([brain]), machine: "machine@brain"});
  }
  for (const b of Object.values((state && state.bodies) || {})) {
    if (!b.version || b.version === u.latest) continue;
    const host = b.host || "?";
    const seen = hosts.get(host) || {versions: new Set(), machine: null};
    seen.versions.add(b.version);
    seen.machine = seen.machine || b.machine || null;
    hosts.set(host, seen);
  }
  return [...hosts].map(([host, seen]) => {
    const line = el("p", "notes", tr("{host} is on {v}", {host, v: [...seen.versions].join(", ")}));
    const asked = seen.machine && (u.machines || {})[seen.machine];
    if (asked && MACHINE_SAYS[asked.state]) {
      line.append(" · ", MACHINE_SAYS[asked.state](asked));
    }
    if (seen.machine && (!asked || asked.state === "failed")) {
      const go = el("button", "mini yes", tr("Update"));
      go.type = "button";
      go.onclick = () => {
        go.disabled = true;
        api("update/machine", {method: "POST", body: {machine: seen.machine}})
          .then(drawUpdate).catch(() => { go.disabled = false; });
      };
      line.append(" ", go);
    }
    return line;
  });
}
/* The brain asks GitHub once a day, so the page may know an older release
   than the one that is out: asking again must always be one press, and a
   machine behind is a reason to ask, not a reason to hide the button. */
function checkAgain() {
  const ask = el("button", "mini", tr("Check for updates…"));
  ask.type = "button";
  ask.onclick = () => {
    ask.disabled = true;
    api("update/check", {method: "POST"}).then(drawUpdate)
      .catch(() => { ask.disabled = false; });
  };
  return ask;
}
export function drawUpdate(u) {
  deps.setUpdateState(u);
  const box = $("update");
  // The brain may be on the newest while a machine is not: its row still shows.
  const behind = u && u.state === "current" ? machinesBehind(u) : [];
  if (behind.length) {
    box.hidden = false; box.classList.remove("bad");
    box.replaceChildren(el("b", "", tr("heare {v} is out", {v: u.latest})), ...behind,
                        checkAgain());
    return;
  }
  if (!u || !["idle", "available", "downloading", "backing_up", "installing", "updated", "failed"].includes(u.state)) {
    box.hidden = true; return;
  }
  box.hidden = false;
  box.classList.toggle("bad", u.state === "failed");
  const parts = [];
  if (u.state === "available") {
    parts.push(el("b", "", tr("heare {v} is out", {v: u.latest})), el("span", "", tr("you have {v}", {v: u.current})));
    if (u.can_install) {
      const go = el("button", "mini yes", tr("Update"));
      go.type = "button";
      go.onclick = () => {
        go.disabled = true;
        api("update/install", {method: "POST"}).then(drawUpdate)
          .catch(why => drawUpdate({...u, state: "failed", error: typeof why === "string" && why ? why : tr("the update could not start")}));
      };
      parts.push(go);
    } else if (u.page) {
      const link = el("a", "", tr("release page"));
      link.href = u.page; link.target = "_blank"; link.rel = "noopener";
      parts.push(link);
    }
    parts.push(...machinesBehind(u));
    if (u.notes) parts.push(el("p", "notes", u.notes));
  } else if (u.state === "idle") {
    // A brain that has not asked yet says so and can be asked: silence here
    // once hid every update for hours (15 November).
    const ask = el("button", "mini", tr("Check for updates…"));
    ask.type = "button";
    ask.onclick = () => {
      ask.disabled = true;
      api("update/check", {method: "POST"}).then(drawUpdate)
        .catch(() => { ask.disabled = false; });
    };
    parts.push(ask);
  } else if (u.state === "failed") {
    parts.push(el("b", "", tr("The update failed")), el("span", "", u.error || ""));
    const again = el("button", "mini", tr("Check again"));
    again.type = "button";
    again.onclick = () => { again.disabled = true; api("update/check", {method: "POST"}).then(drawUpdate).catch(() => { again.disabled = false; }); };
    parts.push(again);
  } else {
    parts.push(el("span", "", UPDATE_SAYS[u.state](u)));
  }
  box.replaceChildren(...parts);
}

export function spark() {
  if (!speeds.length) return;
  const last = speeds[speeds.length - 1], sorted = [...speeds].sort((a, b) => a - b);
  $("speed").textContent = tr("{last} s · median {mid} s", {last: last.toFixed(1), mid: sorted[Math.floor(sorted.length / 2)].toFixed(1)});
  const max = Math.max(...speeds, 1), w = 70 / Math.max(speeds.length, 8);
  $("spark").innerHTML = speeds.map((v, i) => `<rect x="${i * w}" y="${16 - v / max * 15}" width="${Math.max(w - 1.5, 1)}" height="${v / max * 15}" fill="currentColor" opacity=".55"/>`).join("");
}

// A task event replaces its step on every change; remember the last few so a
// long run does not read as the same word three times.
export function noteTask(e) {
  deps.noteActivity(e.step || e.request);
  const key = `${e.id}`;
  let entry = stepLog.get(key);
  if (!entry || entry.request !== e.request) { entry = {request: e.request, steps: []}; stepLog.set(key, entry); }
  const last = entry.steps[entry.steps.length - 1];
  if (e.step && (!last || last.step !== e.step)) entry.steps.push({executor: e.executor, step: e.step});
  entry.steps = entry.steps.slice(-3);
}

let held = [], holding = {live: [], permission: null, question: null, approval: null};
let askSeen = "";
const holdShow = () => {
  const waiting = (holding.permission ? 1 : 0) + (holding.question ? 1 : 0) + (holding.approval ? 1 : 0) + held.length;
  const need = $("mneed");
  need.hidden = !waiting;
  need.textContent = waiting > 9 ? "9+" : String(waiting);
  need.title = waiting ? tr("On my mind") : "";
};
const holdTitle = text => {
  const title = el("div", "atitle");
  title.append(el("i"), document.createTextNode(text));
  return title;
};
/* What is waiting is a card at the foot of the feed, where the person is
   already reading: a leave, a question, a running hand, a held thought. */
function permissionCard(permission) {
  const box = el("div", "ask hold-card");
  box.append(holdTitle(tr("HANDS ASK FOR PERMISSION")),
             el("p", "", tr("{who} wants to: {what}", {who: permission.executor, what: permission.what})));
  if (permission.tier) box.append(el("p", "why", tr("This is a {tier} action.", {tier: permission.tier})));
  if (permission.detail) box.append(el("pre", "detail", permission.detail));
  if (permission.why) box.append(el("p", "why", tr("I ask because {why}", {why: permission.why})));
  const acts = el("div", "acts");
  const answer = (allow, scope) => api(`permission/${permission.id}`, {method: "POST", body: {allow, scope}});
  if (permission.tier) {
    // A yes lasts as long as the person says: this call, this action for the
    // task, or every such action for the session weighted by its tier.
    const once = el("button", "btn primary", tr("Allow once"));
    const task = el("button", "btn", tr("Allow for this task"));
    const session = el("button", "btn", tr("Allow for this session"));
    const no = el("button", "btn", tr("Deny"));
    for (const b of [once, task, session, no]) b.type = "button";
    once.onclick = () => answer(true, "once");
    task.onclick = () => answer(true, "task");
    session.onclick = () => answer(true, "session");
    no.onclick = () => answer(false, "once");
    acts.append(once, task, session, no);
  } else {
    // An older card, from a part that does not yet send a tier.
    const yes = el("button", "btn primary", tr("Allow")), no = el("button", "btn", tr("Not now"));
    yes.type = "button"; no.type = "button";
    yes.onclick = () => answer(true, "once");
    no.onclick = () => answer(false, "once");
    acts.append(yes, no);
  }
  box.append(acts);
  return box;
}
function approvalCard(approval) {
  const box = el("div", "ask hold-card");
  box.append(holdTitle(tr("HANDS ASK FOR PERMISSION")),
             el("p", "", approval.reason || approval.tool || tr("Allow")));
  const acts = el("div", "acts");
  const yes = el("button", "btn primary", tr("Allow")), no = el("button", "btn", tr("Not now"));
  yes.type = "button"; no.type = "button";
  const reply = word => {
    yes.disabled = no.disabled = true;
    api("input", {method: "POST", body: {kind: "heard", channel: "screen", text: word, addressed: true}})
      .catch(() => { yes.disabled = no.disabled = false; });
  };
  yes.onclick = () => reply("yes");
  no.onclick = () => reply("no");
  acts.append(yes, no);
  box.append(acts);
  return box;
}
function questionCard(question) {
  const box = el("div", "ask hold-card");
  box.append(holdTitle(tr("HANDS")), el("p", "", tr("{who} asks: {what}", {who: question.executor, what: question.text})));
  const field = el("input"); field.placeholder = tr("Answer…"); field.autocomplete = "off";
  const send = el("button", "btn primary", tr("Send"));
  const reply = () => {
    const text = field.value.trim();
    if (!text) return;
    send.disabled = true;
    api(`answer/${question.id}`, {method: "POST", body: {text}}).catch(() => { send.disabled = false; });
  };
  send.onclick = reply;
  field.onkeydown = e => { if (e.key === "Enter") reply(); };
  const row = el("div", "pair"); row.append(field, send);
  box.append(row);
  return box;
}
function taskCard(t) {
  const card = el("div", "task hold-card");
  const line = el("div", "taskline");
  const how = {running: t.step || tr("working"), done: tr("done"), failed: tr("failed"), stopped: tr("stopped")}[t.status];
  const secs = Math.round((t.ended || Date.now() / 1000) - t.started);
  line.append(el("i", "sdot"), el("b", "", t.executor || tr("Hands")), el("span", "", [how, tr("{s} s", {s: secs})].filter(Boolean).join(" · ")));
  if (t.run_id) line.append(el("span", "", tr("run {id}", {id: t.run_id})));
  if (t.status === "running") {
    const stop = el("button", "mini", tr("stop"));
    stop.type = "button";
    stop.onclick = () => api(`tasks/${t.id}/stop`, {method: "POST"});
    line.append(stop);
  }
  card.append(line);
  if (t.request) card.append(el("p", "taskwhat", t.request));
  if (t.plan) {
    // A plan is folded: its steps are there when wanted, not before the work.
    const plan = el("details", "tsteps");
    plan.append(el("summary", "", tr("plan")));
    for (const step of String(t.plan).split("\n").map(line => line.trim()).filter(Boolean))
      plan.append(el("div", "", step));
    card.append(plan);
  }
  const logged = stepLog.get(`${t.id}`);
  if (logged && logged.request === t.request) {
    // The title already carries the step in flight; the trail holds the
    // ones before it, so the card never says the same thing twice.
    const steps = t.status === "running" && logged.steps.at(-1)?.step === t.step
      ? logged.steps.slice(0, -1) : logged.steps;
    if (steps.length) {
      const trail = el("div", "tsteps");
      for (const step of steps) trail.append(el("div", "", `· ${step.step}`));
      card.append(trail);
    }
  }
  if (t.status === "running") {
    const field = el("input");
    field.placeholder = tr("Steer this run…");
    field.autocomplete = "off";
    const steer = el("button", "mini", tr("steer"));
    steer.type = "button";
    const send = () => {
      const text = field.value.trim();
      if (!text) return;
      steer.disabled = true;
      api(`tasks/${t.id}/steer`, {method: "POST", body: {text}}).then(answer => {
        steer.disabled = false;
        if (answer && answer.steered) { field.value = ""; toast(tr("Steered.")); }
        else toast(tr("That run could not be steered."));
      }).catch(() => { steer.disabled = false; toast(tr("That run could not be steered.")); });
    };
    steer.onclick = send;
    field.onkeydown = e => { if (e.key === "Enter") send(); };
    const row = el("div", "pair");
    row.append(field, steer);
    card.append(row);
  }
  return card;
}
function intentCard(i) {
  const words = {soma: tr("unfinished"), reminder: tr("a reminder"), task_done: tr("done"), task_failed: tr("failed")};
  const card = el("div", "task hold-card");
  const line = el("div", "taskline");
  const dots = "●".repeat(i.weight) + "○".repeat(Math.max(0, 3 - i.weight));
  line.append(el("i", "sdot"), el("b", "", i.what), el("span", "", [words[i.why] || "", dots].filter(Boolean).join(" · ")));
  card.append(line);
  const acts = el("div", "acts");
  const now = el("button", "mini yes", tr("say now")), no = el("button", "mini", tr("not now"));
  now.type = "button"; no.type = "button";
  now.onclick = () => api(`intents/${i.id}/now`, {method: "POST"}).then(heldNow);
  no.onclick = () => api(`intents/${i.id}/drop`, {method: "POST"}).then(heldNow);
  acts.append(now, no);
  card.append(acts);
  return card;
}
function renderHold(jump = false) {
  const hold = $("hold");
  if (!hold) return;
  // A question is answered in this card: a refresh must not take the field
  // out from under the person who is typing in it.
  if (typingIn(hold)) { holdShow(); return; }
  const parts = [];
  if (holding.permission) parts.push(permissionCard(holding.permission));
  if (holding.approval) parts.push(approvalCard(holding.approval));
  if (holding.question) parts.push(questionCard(holding.question));
  for (const t of holding.live || []) parts.push(taskCard(t));
  for (const i of held) parts.push(intentCard(i));
  hold.replaceChildren(...parts);
  hold.hidden = !parts.length;
  holdShow();
  if (jump) deps.feedToEnd(true);
}
export function drawIntents() { renderHold(); }
const heldNow = () => api("intents")
  .then(r => { held = r.intents || []; renderHold(); })
  .catch(() => {});

export function tasks(list, permission, question, approval = null) {
  const live = list.filter(t => t.status === "running" || Date.now() / 1000 - (t.ended || 0) < 180);
  const key = `${permission ? permission.id : ""}/${question ? question.id : ""}/${approval ? approval.thread_id : ""}`;
  const jump = key !== askSeen && Boolean(permission || question || approval);
  askSeen = key;
  holding = {live, permission, question, approval};
  renderHold(jump);
}


const SHEET = [...document.styleSheets[0].cssRules].filter(r => r.selectorText && r.selectorText.startsWith(".w ")).map(r => r.cssText).join("\n");
const NAMES = ["--bg","--card","--card-2","--line","--ink","--soft","--accent","--accent-ink","--ok","--warn","--bad","--info","--sans","--mono"];
// Read from the chat, not the page: a live card wears the same colours.
const vars = () => { const c = getComputedStyle($("chat")); return NAMES.map(v => `${v}:${c.getPropertyValue(v)}`).join(";"); };
// What a live widget may ask for. It runs in a sealed frame and reaches
// the page only through these: the machine's state, never the person's
// conversation or memory, and it can never speak as the person.
const MAY_GET = /^(system|state|tasks)$/;
const BRIDGE = `<script>
const heare = { _n: 0, _w: {},
  get(path) { return new Promise((ok, no) => { const id = ++this._n; this._w[id] = [ok, no]; parent.postMessage({heare: "get", id, path}, "*"); }); } };
addEventListener("message", e => { const w = heare._w[e.data && e.data.id]; if (!w) return; delete heare._w[e.data.id]; e.data.error ? w[1](new Error(e.data.error)) : w[0](e.data.data); });
new ResizeObserver(() => parent.postMessage({heare: "size", h: document.documentElement.scrollHeight}, "*")).observe(document.documentElement);
<\/script>`;
// The frame's body carries the widget's id, so a rule written for
// `#blk-clock .big` reaches the inside of a live widget too.
export const framed = (html, id) => `<!doctype html><meta charset="utf-8"><style>:root{color-scheme:dark;${vars()}} *{box-sizing:border-box} html,body{margin:0;background:transparent;color:var(--ink);font:14px/1.55 var(--sans);overflow:hidden} ${SHEET}</style>${BRIDGE}<body class="w" id="blk-${id}">${html}`;

// The page is a body too: it knocks so the person sees it among the parts,
// and knocks again whenever its stream reconnects (a brain restarted).
export const knock = () => api("bodies", {method: "POST", body: {
  channel: "web", forms: ["input", "output"], about: "a page in the browser",
  ui: [
    {name: "aloud", kind: "toggle", label: tr("Hear the reply"), value: aloud},
    {name: "state", kind: "label", label: "State", value: "this window", head: true},
  ]}}).then(answer => { webPid = (answer && answer.pid) || webPid; }).then(() => api("input", {method: "POST", body: {
    kind: "state", channel: "web", values: {aloud}}})).catch(() => {});
if (!DEMO) knock();
addEventListener("message", ev => {
  const m = ev.data, frame = [...document.querySelectorAll("#feed iframe, #flow iframe, #pinpreview iframe, #sheet iframe, #livefull iframe")].find(f => f.contentWindow === ev.source);
  if (!m || !m.heare || !frame) return;
  if (m.heare === "size") {
    if (frame.id !== "livefull-frame") frame.style.height = Math.min(Math.max(m.h, 40), 900) + "px";
  }
  else if (m.heare === "get") {
    if (!MAY_GET.test(String(m.path))) return ev.source.postMessage({id: m.id, error: "not allowed"}, "*");
    api(m.path).then(data => ev.source.postMessage({id: m.id, data}, "*"), err => ev.source.postMessage({id: m.id, error: String(err)}, "*"));
  }
});

/* ── controls ── */
export const turn = (part, name, value) => DEMO
  ? Promise.resolve().then(() => {
      const body = state && state.bodies && state.bodies[part];
      if (!body) return;
      body.values = {...(body.values || {}), [name]: value};
      if (name === "mic" && voice) voice.mic = !!value;
      deps.parts(state.bodies);
      show(); deps.drawTopbar();
    })
  : api("controls", {method: "POST", body: {part, name, value}}).catch(() => {});

/* ── talking to it, and hearing it back ── */
const speech = window.speechSynthesis;
/* Every open page sees every reply, but only the page that asked says it
   aloud: two pages with "Чути" on were two voices reading one answer. */
export const ask = text => {
  askedHere = true;
  const files = deps.getPending().map(f => f.id);
  deps.clearPending();
  const mic = Boolean(deps.isMicActive && deps.isMicActive());
  const reply_on = mic && deps.usesVoiceOut && deps.usesVoiceOut() ? "voice" : "screen";
  return api("message", {method: "POST", body: {text, files, mic, reply_on}});
};
export const speak = (text, channel, force = false) => {
  if (!text) return;
  deps.startAgentSubtitles(text, true);
  if (!speech || (deps.usesVoiceOut && deps.usesVoiceOut())) return;
  const want = aloud || (deps.isMicActive && deps.isMicActive());
  if (!force && (!want || (channel !== "screen" && channel !== "web"))) return;
  speech.cancel();
  const said = new SpeechSynthesisUtterance(text);
  said.lang = LOCALE;
  said.onboundary = ev => {
    if (typeof ev.charIndex === "number") deps.syncAgentSubtitleChar(ev.charIndex);
  };
  said.onend = said.onerror = () => { deps.finishAgentSubtitles(); };
  speech.speak(said);
};
export const setAloud = on => {
  aloud = !!on;
  localStorage.setItem("heare.aloud", aloud ? "1" : "0");
  if (!aloud) {
    if (speech) speech.cancel();
    deps.finishAgentSubtitles();
  }
  if (webPid) api("input", {method: "POST", body: {
    kind: "state", channel: "web", values: {aloud}}}).catch(() => {});
  deps.drawTopbar();
};


// Back from a restore: the brain restarted and the page with it. Here, at
// the end, because the drawer needs everything above it defined.

