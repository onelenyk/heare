import { $, DEMO, api, el, tr, trn } from "./core.js";
import { DEMO_CONTEXT } from "./demo.js";

let deps = {
  getState: () => null,
  getMachineList: () => [],
  openSheet: () => {},
  DEMO_CONTEXT,
};

export function configureContext(next) {
  deps = {...deps, ...next};
}

const tokens = text => Math.ceil(String(text ?? "").length / 4);
/* The prompt's blocks are named in English for the model; the person reads
   them in their own language. */
const BLOCK_TITLES = {
  system: tr("system"), persona: tr("persona"), laws: tr("laws"),
  memory: tr("memory"), "the canvas": tr("the canvas"),
  "the conversation": tr("the conversation"),
};
const blockTitle = t => BLOCK_TITLES[t] || tr(t);
const ROLE_COLOR = {system: "var(--accent)", user: "var(--info)", assistant: "var(--ok)",
                    running: "var(--warn)", failed: "var(--bad)"};
const kNum = n => n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n);
function ctxBit(title, text, cls, from) {
  const bit = el("div", "ctxbit");
  const role = String(cls || "").split(" ").find(x => ROLE_COLOR[x]);
  if (role) bit.style.setProperty("--role", ROLE_COLOR[role]);
  if (title) bit.append(el("b", "", blockTitle(title)));
  bit.append(el("small", "", kNum(tokens(text))), el("p", "", text));
  if (from) bit.append(el("i", "from", from));
  return bit;
}
function ctxSec(title, count) {
  const row = el("div", "msec");
  row.append(el("b", "", title));
  if (count != null && count !== "") row.append(el("span", "", String(count)));
  return row;
}
function ctxKv(label, value) {
  const row = el("div", "kv");
  row.append(el("span", "", label), el("b", "", value));
  return row;
}
// Where a paragraph comes from, read off how it opens. What matches nothing
// is the persona: it is what the prompt is built from when nothing else adds.
const SOURCES = [
  [/^\[found in memory/, "heare-memory · recall"],
  [/^\[/, "heare-memory · always"],
  [/^The canvas/, "api/timeline.py"],
  [/^The laws/, "core/laws.py"],
  [/^(Your body|No bodies)/, "prompt/body.py"],
];
const sourceOf = text => (SOURCES.find(([opens]) => opens.test(text)) || [0, "prompt/persona.py"])[1];
// The prompt is built of paragraphs; a block of data names itself: «[what — …]».
function promptBits(text) {
  return text.split(/\n{2,}/).filter(p => p.trim()).map(p => {
    const named = p.match(/^\[([^\]\n]*?)(?: — [^\]\n]*)?\]\n?/);
    return named ? ctxBit(named[1], p.slice(named[0].length), "system", sourceOf(p))
      : ctxBit("", p, "system", sourceOf(p));
  });
}
function verbBit(verb) {
  const v = verb.function || verb;
  const takes = Object.keys((v.parameters || v.input_schema || {}).properties || {});
  return ctxBit(v.name, v.description || "", "system", takes.length ? `(${takes.join(", ")})` : "");
}
const ROLES = {user: () => tr("Person"), assistant: () => tr("Assistant")};
let ctxSeen = "", ctxNow = null, ctxPicked = null;  // null: follow the newest turn
function ctxMeasure(turn) {
  const size = m => tokens(m.content || "");
  const system = turn.messages.filter(m => m.role === "system").reduce((s, m) => s + size(m), 0);
  const talk = turn.messages.reduce((s, m) => s + size(m), 0) - system;
  const verbs = tokens(JSON.stringify(turn.verbs || []));
  return {system, talk, verbs, total: system + talk + verbs};
}
function ctxCause(turn, before) {
  const had = new Set((before ? before.messages : []).map(m => m.content));
  const fresh = turn.messages.filter(m => m.role !== "system" && !had.has(m.content));
  const files = fresh.flatMap(m => [...(m.content || "").matchAll(/^«(.+?)»(?::| \()/gm)].map(x => x[1]));
  return {fresh: new Set(fresh.map(m => m.content)), files};
}
function ctxTimeline(turns, shown) {
  const row = el("div", "timeline"), top = Math.max(...turns.map(t => ctxMeasure(t).total), 1);
  turns.forEach((turn, i) => {
    const size = ctxMeasure(turn), before = i ? ctxMeasure(turns[i - 1]).total : size.total;
    const change = size.total - before, tick = el("button", i === shown ? "tick on" : "tick");
    tick.type = "button";
    const stack = el("span", "stack");
    [["verbs", size.verbs], ["system", size.system], ["talk", size.talk]].forEach(([cls, n]) => {
      const part = el("i", cls); part.style.height = `${n / top * 100}%`; stack.append(part);
    });
    tick.append(el("em", change > 0 ? "up" : change < 0 ? "down" : "", i && change ? `${change > 0 ? "+" : ""}${change}` : ""), stack);
    tick.onclick = () => { ctxPicked = i === turns.length - 1 ? null : turn.at; drawContext(); };
    row.append(tick);
  });
  return row;
}
const runningFor = started => {
  if (!started) return "—";
  const mins = Math.max(0, Math.round((Date.now() / 1000 - started) / 60));
  return mins < 60 ? tr("{m} min", {m: mins}) : tr("{h} h {m} min", {h: Math.floor(mins / 60), m: mins % 60});
};
export function drawContext() {
  const now = ctxNow, turns = now.turns || [];
  const main = el("section", "ctxmain"), side = el("aside", "ctxside");
  let shown = turns.findIndex(t => t.at === ctxPicked);
  if (shown < 0) { shown = turns.length - 1; ctxPicked = null; }
  const turn = turns[shown];
  if (turn) {
    const before = turns[shown - 1], size = ctxMeasure(turn), all = turn.messages;
    const cause = before ? ctxCause(turn, before) : {fresh: new Set(), files: []};
    const change = before ? size.total - ctxMeasure(before).total : 0;
    const used = size.system + size.talk;
    main.append(ctxSec(tr("Context"), (used / Math.max(now.limit, 1) * 100).toFixed(1) + "%"));
    const gauge = el("div", "gauge");
    gauge.append(el("b", "", kNum(size.total)), el("span", "", tr("tokens")));
    if (change) gauge.append(el("span", change > 0 ? "delta up" : "delta down", `${change > 0 ? "+" : ""}${change}`));
    cause.files.forEach(name => gauge.append(el("span", "delta file", name)));
    gauge.append(el("time", "", new Date(turn.at * 1000).toLocaleTimeString()));
    const fill = el("div", used > now.limit ? "fill over" : "fill");
    const part = (n, cls) => { const i = el("i", cls); i.style.width = `${n / Math.max(used, now.limit) * 100}%`; return i; };
    fill.append(part(size.system), part(size.talk, "talk"));
    const legend = el("div", "legend");
    legend.append(el("span", "", `${tr("System prompt")} ${kNum(size.system)}`),
                  el("span", "talk", `${tr("Conversation")} ${kNum(size.talk)}`),
                  el("span", "verbs", `${tr("verbs")} ${kNum(size.verbs)}`),
                  el("span", "budget", `${used} / ${now.limit}`));
    main.append(gauge, fill, legend, ctxTimeline(turns, shown));
    const system = all.filter(m => m.role === "system");
    const bits = system.flatMap(m => promptBits(m.content || ""));
    if (bits.length) {
      main.append(ctxSec(tr("What is in the prompt"), bits.length));
      const list = el("div", "bitlist");
      bits.forEach(b => list.append(b));
      main.append(list);
    }
    const talk = all.filter(m => m.role !== "system");
    if (talk.length) {
      main.append(ctxSec(tr("Conversation"), kNum(size.talk)));
      const list = el("div", "bitlist");
      talk.forEach(m => list.append(ctxBit(ROLES[m.role] ? ROLES[m.role]() : m.role, m.content || "",
        `${m.role}${cause.fresh.has(m.content) ? " fresh" : ""}`, "core.history")));
      main.append(list);
    }
    if (turn.verbs && turn.verbs.length) {
      main.append(ctxSec(tr("verbs"), turn.verbs.length));
      const list = el("div", "bitlist");
      turn.verbs.forEach(v => list.append(verbBit(v)));
      main.append(list);
    }
  } else {
    main.append(el("div", "note", tr("No turn yet.")));
  }

  const live = deps.getState() || {}, run = live.running || {}, s = live.session || {};
  side.append(ctxSec(tr("This run")));
  side.append(ctxKv(tr("Session"), tr("turns: {n}", {n: s.turns || 0})),
             ctxKv(tr("Replies"), String(s.turns || 0)),
             ctxKv(tr("Running"), runningFor(s.started)),
             ctxKv(tr("Version"), run.version ? `v${run.version}${run.commit ? " · " + run.commit : ""}` : "—"),
             ctxKv(tr("model"), ($("model").textContent || "—").trim()),
             ctxKv(tr("around"), ($("around").textContent || "—").trim()),
             ctxKv(tr("reply"), ($("speed").textContent || "—").trim()));
  const machines = deps.getMachineList();
  side.append(ctxSec(tr("Machines"), machines.length || ""));
  if (machines.length) {
    for (const m of machines) side.append(ctxKv(m.alias || m.name, tr("parts: {n}", {n: (m.parts || []).length})));
  } else side.append(el("p", "note", tr("no part is connected")));
  side.append(ctxSec(tr("Hands"), (now.tasks || []).length));
  if (!(now.tasks || []).length) side.append(el("p", "note", tr("No tasks yet.")));
  for (const t of now.tasks || []) side.append(ctxKv(`#${t.id} ${t.executor || ""}`, t.status));

  const grid = el("div", "ctxgrid");
  grid.append(main, side);
  $("page-context").replaceChildren(grid);
}

export async function showContext() {
  if (DEMO) { ctxNow = deps.DEMO_CONTEXT; ctxSeen = JSON.stringify(deps.DEMO_CONTEXT); drawContext(); return; }
  const now = await api("context").catch(() => null);
  if (!now) return;
  const seen = JSON.stringify(now);
  if (seen === ctxSeen) return;
  ctxSeen = seen; ctxNow = now;
  drawContext();
}
setInterval(() => { if (!$("page-context").hidden) showContext(); }, 3000);


export function openDetails() {
  deps.openSheet(tr("Details"), "details");
  $("page-context").hidden = false;
  showContext();
}
