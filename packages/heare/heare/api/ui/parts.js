import { $, api, el, tr } from "./core.js";
import { controlsFor, terminalView, truth } from "./controls.js";

export const FORM = {input: tr("input"), output: tr("output"), executor: tr("executor")};
export const PART_LABEL = {
  web: tr("Page"),
  eyes: tr("Eyes"),
  text: tr("Chat"),
  voice: tr("Voice"),
  opencode: tr("CLI hands"),
  sources: tr("Sources"),
  "native-hands": tr("Native hands"),
};
const PART_WHAT = {
  voice: tr("listens and speaks"),
  eyes: tr("what is in front, whether you are here, whether something plays"),
  sources: tr("the weather and more: what is around now"),
  opencode: tr("an agent acts in the system: code, files, commands"),
  "native-hands": tr("local files and shell commands"),
  web: tr("a page in the browser"),
  text: tr("a conversation in the terminal"),
};
export const PART_STATE = {
  pending: tr("waiting"),
  approved: tr("connected"),
  away: tr("not connected"),
  rejected: tr("rejected"),
  expired: tr("timed out"),
};
export const PART_PLACE = {voice: 1, eyes: 2, "native-hands": 3, opencode: 3, sources: 6, text: 7};

const PART_ICON = {
  voice: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21"/></svg>`,
  eyes: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 12S6 5.8 12 5.8 21.5 12 21.5 12 18 18.2 12 18.2 2.5 12 2.5 12Z"/><circle cx="12" cy="12" r="2.6"/></svg>`,
  hands: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M8 12V5.3a1.4 1.4 0 0 1 2.8 0V11"/><path d="M10.8 10.6V4.3a1.4 1.4 0 0 1 2.8 0v6.3"/><path d="M13.6 10.6V6.2a1.4 1.4 0 0 1 2.8 0V14a6 6 0 0 1-6 6h-.3a4.8 4.8 0 0 1-4.8-4.8v-3.6a1.4 1.4 0 0 1 2.8 0v2"/></svg>`,
  page: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M3 9h18M6.4 6.6h.01M8.9 6.6h.01"/></svg>`,
  sources: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3.1 3.2 3.1 14.8 0 18M12 3c-3.1 3.2-3.1 14.8 0 18"/></svg>`,
  machines: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01"/></svg>`,
  text: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M5 6h14M5 10h14M5 14h9M5 18h6"/></svg>`,
};
const partIcon = b => PART_ICON[b.channel] || PART_ICON[PART_LABEL[b.channel]] || PART_ICON.machines;

const cards = new Map();
let drawerPid = null;
let unpairing = null;

let deps = {
  getState: () => null,
  getWebPid: () => null,
  getMachineList: () => [],
  drawFleet: () => {},
  turn: () => Promise.resolve(),
};

export function configureParts(next) {
  deps = {...deps, ...next};
}

const placeOf = (pid, b) => {
  const webPid = deps.getWebPid();
  return b.state === "pending" ? 0
    : pid === webPid ? 4 : pid.startsWith("window@") ? 5
    : PART_PLACE[b.channel] ?? ((b.forms || []).includes("executor") ? 3 : 8);
};

const isChip = (pid, b) => !["approved", "pending"].includes(b.state)
  || (pid.startsWith("window@") && pid !== deps.getWebPid());

const nameOf = (pid, b) => (pid === deps.getWebPid() ? tr("Page")
  : pid.startsWith("window@") ? tr("page · {host}", {host: b.host || pid.slice(7)})
  : PART_LABEL[b.channel] || b.channel || pid);

export const typingIn = node => {
  const now = document.activeElement;
  if (!now || !node.contains(now)) return false;
  if (now.tagName === "TEXTAREA" || now.tagName === "SELECT") return true;
  return now.tagName === "INPUT" && !["checkbox", "radio", "button", "submit", "reset"].includes(now.type);
};

export async function keyAsks() {
  const box = $("key-asks");
  if (!box) return;
  let asked = [];
  try { asked = await api("keys/asked"); } catch { return; }
  const hosts = new Map();
  for (const a of asked) {
    const host = a.pid.split("@")[1] || a.pid;
    hosts.set(host, [...(hosts.get(host) || []), a]);
  }
  box.replaceChildren(...[...hosts].map(([host, list]) => {
    const row = el("div", "key-ask");
    const line = list.map(a => `${a.pid.split("@")[0]}: ${a.key} (${a.version || "?"})`).join(", ");
    const say = el("div", "", tr(list.some(a => a.update) ? "{host} updated and asks for keys again" : "{host} asks for keys", {host}));
    const what = el("div", "key-ask-what", line);
    const yes = el("button", "mini yes", tr("Allow")), no = el("button", "mini", tr("Refuse"));
    const answer = allow => api("keys/answer", {method: "POST", body: {host, allow}}).then(keyAsks);
    yes.onclick = () => answer(true);
    no.onclick = () => answer(false);
    row.append(say, what, yes, no);
    return row;
  }));
}

export function partCall(pid, what, btn) {
  btn.disabled = true;
  api(`bodies/${encodeURIComponent(pid)}/${what}`, {method: "POST"}).catch(() => { btn.disabled = false; });
}

function lit(pid, on) {
  for (const n of document.querySelectorAll("#partwidgets [data-pid]"))
    if (n.dataset.pid === pid) n.classList.toggle("lit", on);
}

export function partRow(pid, b) {
  const webPid = deps.getWebPid();
  const row = el("div", "partrow");
  row.append(el("span", "pdot " + b.state));
  row.append(el("b", "pname", (PART_LABEL[b.channel] || b.channel || pid) + (pid === webPid ? tr(" · this") : "")));
  row.append(el("span", "pstate " + b.state, PART_STATE[b.state] || b.state));
  row.onmouseenter = () => lit(pid, true);
  row.onmouseleave = () => lit(pid, false);
  const acts = el("div", "pactions");
  if (b.state === "pending") {
    const yes = el("button", "mini yes", tr("Approve")), no = el("button", "mini", tr("Reject"));
    yes.onclick = () => partCall(pid, "approve", yes);
    no.onclick = () => partCall(pid, "reject", no);
    acts.append(yes, no);
  } else if (pid.startsWith("window@") && unpairing === pid) {
    row.classList.add("asking");
    const yes = el("button", "mini yes", tr("Disconnect")), no = el("button", "mini", tr("No"));
    yes.onclick = () => { unpairing = null; partCall(pid, "forget", yes); };
    no.onclick = () => { unpairing = null; const st = deps.getState(); parts(st && st.bodies); };
    acts.append(el("span", "pstate", pid === webPid ? tr("this page will ask for a code") : tr("the window will ask for a code")), yes, no);
  } else if (pid.startsWith("window@")) {
    const gone = el("button", "mini", tr("Disconnect"));
    gone.title = tr("take this window's key away");
    gone.onclick = () => { unpairing = pid; const st = deps.getState(); parts(st && st.bodies); };
    acts.append(gone);
  } else {
    const gone = el("button", "mini", tr("Forget"));
    gone.onclick = () => partCall(pid, "forget", gone);
    acts.append(gone);
  }
  row.append(acts);
  return row;
}

function lasted(seconds) {
  if (seconds < 90) return tr("just now");
  if (seconds < 5400) return tr("{m} min", {m: Math.round(seconds / 60)});
  if (seconds < 172800) return tr("{h} h", {h: Math.round(seconds / 3600)});
  return tr("{d} d", {d: Math.round(seconds / 86400)});
}

function healthText(b) {
  const bits = [];
  if (b.version) bits.push("v" + b.version);
  if (b.started) bits.push(tr("up {for}", {for: lasted(Date.now() / 1000 - b.started)}));
  if (b.started) bits.push(b.restarts ? tr("restarts: {n}", {n: b.restarts}) : tr("no restarts"));
  if (!bits.length && b.host) bits.push(b.host);
  return bits;
}

function bodyControls(pid, b, group = "") {
  const list = (Array.isArray(b.ui) ? b.ui : []).filter(c => (c.group || "") === group && !c.head);
  if (b.state !== "approved" || !list.length) return null;
  const box = el("div", "ctrls");
  const send = (name, value) => deps.turn(pid, name, value);
  const shown = (c, value) => (c.unit != null ? `${value} ${tr(c.unit)}` : Math.round(Number(value) * 100) + "%");
  for (const c of list) {
    const value = truth(b, c);
    if (c.kind === "toggle") {
      const row = el("div", "ctrlrow");
      row.append(el("span", "", tr(c.label || c.name)));
      const sw = el("button", "sw" + (value ? " on" : ""));
      sw.type = "button";
      sw.setAttribute("role", "switch");
      sw.setAttribute("aria-checked", String(Boolean(value)));
      sw.title = value ? tr("on") : tr("off");
      sw.onclick = () => send(c.name, !value);
      row.append(sw);
      box.append(row);
    } else if (c.kind === "slider") {
      const row = el("div", "ctrlslider");
      const range = el("input");
      range.type = "range";
      range.min = c.min ?? 0;
      range.max = c.max ?? 1;
      range.step = c.step ?? 0.05;
      range.value = value;
      const out = el("b", "", shown(c, value));
      range.oninput = () => { out.textContent = shown(c, range.value); };
      range.onchange = () => send(c.name, Number(range.value));
      row.append(el("span", "", tr(c.label || c.name)), range, out);
      box.append(row);
    } else if (c.kind === "label") {
      const row = el("div", "ctrlrow");
      row.append(el("span", "", tr(c.label || c.name)), el("b", "", tr(String(value ?? "—"))));
      box.append(row);
    } else if (c.kind === "choice") {
      const row = el("div", "ctrlrow");
      const pick = el("select");
      for (const o of c.options || []) {
        const option = el("option", "", tr(o.label || o.value));
        option.value = o.value;
        pick.append(option);
      }
      pick.value = value;
      pick.onchange = () => send(c.name, pick.value);
      row.append(el("span", "", tr(c.label || c.name)), pick);
      box.append(row);
    } else if (c.kind === "text") {
      const row = el("div", "ctrlrow");
      const field = el("input");
      field.value = value ?? "";
      field.placeholder = tr(c.hint || "");
      field.autocomplete = "off";
      field.spellcheck = false;
      field.onchange = () => send(c.name, field.value.trim());
      row.append(el("span", "", tr(c.label || c.name)), field);
      box.append(row);
    } else if (c.kind === "button") {
      const push = el("button", "ctrlbtn", tr(c.label || c.name));
      push.type = "button";
      push.onclick = () => send(c.name, true);
      box.append(push);
    } else if (c.kind === "log") {
      if (value) box.append(el("pre", "plog", String(value)));
    } else if (c.kind === "terminal") {
      if (value) box.append(terminalView(pid, String(value)));
    }
  }
  return box.childElementCount ? box : null;
}

function partWidget(pid, b) {
  const st = deps.getState();
  const moving = b.starting || b.stopping;
  const card = el("div", "part pcard" + (b.state === "pending" ? " wait" : "") +
    (moving ? (b.starting ? " starting" : " stopping") : "") + (drawerPid === pid ? " open" : ""));
  card.dataset.pid = pid;
  const top = el("div", "ptop");
  const tile = el("span", "ptile");
  tile.innerHTML = partIcon(b);
  const name = el("b", "sname", nameOf(pid, b));
  name.title = [b.channel, ...(b.forms || []).map(f => FORM[f] || f), b.host,
    b.version && "v" + b.version].filter(Boolean).join(" · ");
  top.append(tile, name);
  const brain = st && st.running && st.running.version;
  if (b.version && brain && b.version !== brain) {
    const odd = el("span", "part-ver", "≠");
    odd.title = tr("the part is v{part}, the brain v{brain}", {part: b.version, brain});
    top.append(odd);
  }
  if (!moving && b.state === "approved" && (b.ui || []).some(c => c.group === "settings")) {
    const open = drawerPid === pid;
    const gear = el("button", "gear" + (open ? " on" : ""), "⚙");
    gear.type = "button";
    gear.title = open ? tr("hide settings") : tr("settings");
    gear.setAttribute("aria-label", gear.title);
    gear.setAttribute("aria-expanded", String(open));
    gear.onclick = () => { drawerPid = open ? null : pid; gear.blur(); const cur = deps.getState(); parts(cur && cur.bodies); };
    top.append(gear);
  }
  card.append(top);
  const head = (b.ui || []).find(c => c.head && c.kind === "label");
  const now = b.starting ? tr("starting") : b.stopping ? tr("stopping")
    : b.state === "approved" && head ? tr(String(truth(b, head) ?? "")) : PART_STATE[b.state] || b.state;
  const stateLine = el("div", "sstate", now);
  if (b.state === "pending" || moving) stateLine.classList.add("wait");
  if (moving) stateLine.prepend(el("i", "spin"));
  card.append(stateLine);
  const what = b.info || PART_WHAT[b.channel] || b.about;
  if (what) card.append(el("p", "sinfo", what));
  const trouble = b.values && b.values.trouble;
  if (trouble) {
    const line = el("p", "ptrouble", "! " + trouble);
    line.title = trouble;
    card.append(line);
  }
  const controls = moving ? null : bodyControls(pid, b);
  if (controls) card.append(controls);
  if (b.state === "pending") {
    card.append(el("p", "phost", b.host || ""));
    const acts = el("div", "pacts");
    const yes = el("button", "mini yes", tr("Approve")), no = el("button", "mini", tr("No"));
    yes.onclick = () => partCall(pid, "approve", yes);
    no.onclick = () => partCall(pid, "reject", no);
    acts.append(yes, no);
    card.append(acts);
  }
  if (drawerPid === pid) {
    const d = el("div", "pdrawer");
    const top2 = el("div", "pdrawer-top");
    const close = el("button", "", "✕");
    close.type = "button";
    close.title = tr("hide settings");
    close.onclick = () => { drawerPid = null; const cur = deps.getState(); parts(cur && cur.bodies); };
    top2.append(el("small", "", tr("settings · {part}", {part: nameOf(pid, b)})), close);
    d.append(top2);
    const settings = controlsFor(pid, b, "settings");
    if (settings) d.append(settings);
    card.append(d);
  }
  if (b.state === "approved") {
    const foot = el("div", "sfoot");
    foot.append(el("i", "dot"));
    const health = healthText(b).join(" · ");
    if (b.starting || b.stopping) {
      foot.append(el("span", "", b.foot || (b.starting ? tr("starting") : tr("stopping"))));
      card.append(foot);
      return card;
    }
    const up = b.started ? tr("up {for}", {for: lasted(Date.now() / 1000 - b.started)}) : "";
    let line = b.foot || "";
    if (!line && b.channel === "web") line = b.host || "";
    if (!line && b.channel === "opencode" && b.values && b.values.agent)
      line = [b.values.agent, up].filter(Boolean).join(" · ");
    if (!line) line = [now, up].filter(Boolean).join(" · ") || health;
    const text = el("span", "", line);
    text.title = health;
    foot.append(text);
    card.append(foot);
  }
  if (b.hears === "all" || b.approves) {
    const badges = el("div", "badges");
    if (b.hears === "all") badges.append(el("span", "badge", tr("hears the whole conversation")));
    if (b.approves) badges.append(el("span", "badge", tr("can give leave with a button")));
    card.append(badges);
  }
  return card;
}

function machineWishes() {
  const byPid = new Map(), byChannel = new Map();
  for (const machine of deps.getMachineList()) {
    if (!machine.reported || machine.state !== "online") continue;
    for (const part of machine.parts || []) {
      const want = part.desired === true || part.desired === false ? part.desired : null;
      if (want === null) continue;
      for (const pid of part.pids || []) byPid.set(pid, want);
      if (!byChannel.has(part.channel)) byChannel.set(part.channel, want);
    }
  }
  return {byPid, byChannel};
}

function withTransitions(map) {
  const all = {...map};
  const {byPid, byChannel} = machineWishes();
  for (const [pid, body] of Object.entries(all)) {
    const want = byPid.has(pid) ? byPid.get(pid) : byChannel.get(body.channel);
    body.stopping = want === false;
  }
  for (const machine of deps.getMachineList()) {
    if (machine.state !== "online" || !machine.reported) continue;
    for (const part of machine.parts || []) {
      if (part.desired !== true || part.why_not || part.state === "unwell") continue;
      const live = b => map[b] && ["approved", "pending"].includes(map[b].state);
      const connected = (part.pids || []).some(live)
        || Object.entries(map).some(([pid, b]) => b.channel === part.channel && live(pid));
      if (connected) continue;
      all[`starting@${machine.name}-${part.name}`] = {
        channel: part.channel,
        state: "approved",
        starting: true,
        name: part.name,
        label: part.label,
        about: part.what,
        host: machine.host,
        values: {},
        ui: [],
        foot: tr("starting"),
      };
    }
  }
  return all;
}

function drawDots(cardsList) {
  const dots = $("dots"), count = $("bodycount"), strip = $("partwidgets");
  if (!dots || !count || !strip) return;
  const n = cardsList.length;
  if (dots.children.length !== n) {
    dots.replaceChildren(...cardsList.map((_, i) => {
      const b = el("button");
      b.type = "button";
      b.setAttribute("aria-label", tr("part {n}", {n: i + 1}));
      b.onclick = () => strip.scrollTo({left: i * strip.clientWidth, behavior: "smooth"});
      return b;
    }));
  }
  const at = () => Math.max(0, Math.min(n - 1, Math.round(strip.scrollLeft / (strip.clientWidth || 1))));
  const show = () => {
    const i = at();
    count.textContent = n ? `${i + 1} / ${n}` : "—";
    [...dots.children].forEach((d, k) => d.classList.toggle("on", k === i));
  };
  show();
  if (!strip.dataset.dots) {
    strip.dataset.dots = "1";
    strip.addEventListener("scroll", () => {
      if (strip._dotRaf) return;
      strip._dotRaf = requestAnimationFrame(() => { strip._dotRaf = 0; show(); });
    }, {passive: true});
  }
}

export function parts(map) {
  const bodies = map || {};
  const grid = $("partwidgets"), all = Object.entries(withTransitions(bodies));
  deps.drawFleet(Object.entries(bodies));
  $("partchips").replaceChildren();
  if (!all.length) {
    grid.replaceChildren(el("p", "empty", tr("no part is connected")));
    drawDots([]);
    return;
  }
  const ordered = [...all].sort((a, b) => placeOf(...a) - placeOf(...b));
  const big = ordered.filter(([pid, b]) => !isChip(pid, b));
  if (drawerPid && !big.some(([pid]) => pid === drawerPid)) drawerPid = null;
  const fresh = big.map(([pid, b]) => {
    const kept = cards.get(pid);
    const card = kept && kept.isConnected && typingIn(kept) ? kept : partWidget(pid, b);
    cards.set(pid, card);
    return card;
  });
  const now = [...grid.children];
  if (now.length === fresh.length && fresh.every((card, i) => card === now[i] || !fresh.includes(now[i]))) {
    fresh.forEach((card, i) => { if (now[i] !== card) now[i].replaceWith(card); });
  } else {
    grid.replaceChildren(...(fresh.length ? fresh : [el("p", "empty", tr("no part is connected now"))]));
  }
  drawDots(big);
}

export function openPart(pid) {
  drawerPid = pid;
  const st = deps.getState();
  parts(st && st.bodies);
  requestAnimationFrame(() => {
    const card = document.querySelector(`#partwidgets [data-pid="${CSS.escape(pid)}"]`);
    if (!card) return;
    card.scrollIntoView({behavior: "smooth", block: "nearest"});
    card.classList.add("lit");
    setTimeout(() => card.classList.remove("lit"), 1600);
  });
}

export function initParts() {
  setInterval(keyAsks, 5000);
  setTimeout(keyAsks, 500);
}
