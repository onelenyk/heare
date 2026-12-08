import { $, LOCALE, api, el, on, tr, trn } from "./core.js";
import { truth } from "./controls.js";

let machineList = [];
let updateState = null;
let machinePoll = 0;
const repairAt = {};

let deps = {
  getState: () => null,
  parts: () => {},
  partRow: () => el("div"),
  partCall: () => {},
  typingIn: () => false,
  openPart: () => {},
  PART_LABEL: {},
  PART_PLACE: {},
  PART_STATE: {},
};

export function configureMachines(next) {
  deps = {...deps, ...next};
}

export function getMachineList() { return machineList; }
export function setMachineList(list) { machineList = list; }
export function getUpdateState() { return updateState; }
export function setUpdateState(next) { updateState = next; }

const machineTurn = (name, part, isOn) => api(
  `machines/${encodeURIComponent(name)}/parts/${encodeURIComponent(part)}`,
  {method: "POST", body: {on: isOn}},
);

function pollMachines(tries = 12) {
  clearTimeout(machinePoll);
  if (tries <= 0) return;
  machinePoll = setTimeout(() => loadMachines().then(() => pollMachines(tries - 1)), 1500);
}

const machineRename = (name, alias) => api(
  `machines/${encodeURIComponent(name)}`, {method: "PUT", body: {alias}});
const machineForget = name => api(
  `machines/${encodeURIComponent(name)}/forget`, {method: "POST", body: {}});

export async function loadMachines() {
  try {
    const answer = await api("machines");
    machineList = answer.machines || [];
    const st = deps.getState();
    deps.parts(st && st.bodies);
  } catch (_) {}
}

export function machineTitle(machine) {
  const raw = String(machine.alias || machine.name || "");
  const said = raw.replace(/\.(local|lan|home|internal|localdomain)$/i, "")
    .replace(/--+/g, " · ").replace(/-/g, " ").replace(/\s+/g, " ").trim();
  return said || raw;
}

const gib = bytes => (Number(bytes) / 1e9).toFixed(1);
function machineMeter(label, left, whole) {
  if (!(Number(whole) > 0) || !(Number(left) >= 0)) return null;
  const row = el("div", "mmeter");
  const bar = el("span", "mbar"), fill = el("i");
  const used = Math.min(1, Math.max(0, (whole - left) / whole));
  fill.style.width = Math.round(used * 100) + "%";
  if (used >= 0.9) row.classList.add("full");
  bar.append(fill);
  row.append(el("span", "mlabel", label), bar,
             el("span", "mvalue", `${gib(left)} / ${gib(whole)} GB`));
  return row;
}

function machineTop(machine) {
  const top = el("div", "mtop");
  top.append(el("span", "mdot" + (machine.state === "online" ? " on" : "")));
  const name = el("b", "mname", machineTitle(machine));
  if (machine.brain) name.append(el("span", "mbrain", tr("brain")));
  name.title = machine.pid;
  top.append(name, el("span", "mstate", machine.state === "online" ? tr("online") : tr("away")));

  const actions = el("span", "mactions");
  const pencil = el("button", "mact", "✎");
  pencil.type = "button";
  pencil.title = tr("rename");
  pencil.onclick = () => {
    const field = el("input", "mrename");
    field.value = machine.alias || machine.name;
    top.replaceChild(field, name);
    field.focus();
    field.select();
    let done = false;
    const save = () => {
      if (done) return;
      done = true;
      machineRename(machine.name, field.value.trim()).then(loadMachines).catch(loadMachines);
    };
    field.onkeydown = ev => {
      if (ev.key === "Enter") save();
      if (ev.key === "Escape") { done = true; loadMachines(); }
    };
    field.onblur = save;
  };
  actions.append(pencil);

  if (machine.keyed) {
    const drop = el("button", "mact", "✕");
    drop.type = "button";
    drop.title = tr("forget");
    drop.onclick = () => {
      if (drop.dataset.armed !== "1") {
        drop.dataset.armed = "1";
        drop.textContent = "✕?";
        drop.title = tr("forget this machine? its parts stop being trusted");
        setTimeout(() => {
          if (drop.isConnected) { drop.dataset.armed = "0"; drop.textContent = "✕"; }
        }, 4000);
        return;
      }
      machineForget(machine.name).then(loadMachines).catch(loadMachines);
    };
    actions.append(drop);
  }

  const latest = updateState && updateState.latest;
  if (latest && machine.reported && machine.version && machine.version !== latest) {
    const up = el("button", "mact", "↑");
    up.type = "button";
    up.title = tr("Update");
    up.onclick = () => {
      up.disabled = true;
      api("update/machine", {
        method: "POST", body: {machine: machine.brain ? "machine@brain" : machine.pid},
      }).catch(() => { up.disabled = false; });
    };
    actions.append(up);
  }
  top.append(actions);
  return top;
}

async function repairMachine(machine, button) {
  const now = Date.now();
  if (!repairAt[machine.name] || now - repairAt[machine.name] > 4000) {
    repairAt[machine.name] = now;
    button.textContent = tr("Sure?");
    setTimeout(() => {
      if (button.isConnected) button.textContent = tr("re-pair");
      delete repairAt[machine.name];
    }, 4000);
    return;
  }
  delete repairAt[machine.name];
  await machineForget(machine.name).catch(() => {});
  window.open("http://127.0.0.1:9791/", "_blank", "noopener");
}

function machineCard(machine) {
  const card = el("div", "mcard");
  card.append(machineTop(machine));
  const parts = (machine.parts || []).length;
  const system = [machine.platform, machine.arch].filter(Boolean).join(" ");
  const load = machine.load && machine.load.length
    ? `${tr("load")} ${Number(machine.load[0]).toFixed(1)}` : "";
  const line = [machine.version ? "v" + machine.version : "", system,
                parts ? trn(parts, "{n} part", "{n} parts") : "", load]
    .filter(Boolean).join(" · ");
  if (line) card.append(el("div", "mmeta", line));
  const meters = machine.reported
    ? [machineMeter(tr("memory"), machine.mem_free, machine.mem_total),
       machineMeter(tr("disk"), machine.disk_free, machine.disk_total)].filter(Boolean) : [];
  if (meters.length) {
    const box = el("div", "mmeters");
    box.append(...meters);
    card.append(box);
  } else if (machine.seen) {
    card.append(el("div", "mmeta", `${tr("last seen")} ${
      new Date(machine.seen * 1000).toLocaleString(LOCALE,
        {day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"})}`));
  }
  const unwell = (machine.parts || []).filter(p => p.state === "unwell" && p.why);
  if (unwell.length) {
    const alert = el("div", "malert");
    alert.append(el("b", "", tr("a part did not start")));
    for (const part of unwell) {
      const why = el("div", "mwhy");
      why.append(el("b", "", deps.PART_LABEL[part.channel] || tr(part.label || part.name)),
                 el("span", "why", " — " + part.why));
      alert.append(why);
    }
    const repair = el("button", "mini", tr("re-pair"));
    repair.type = "button";
    repair.onclick = ev => { ev.stopPropagation(); repairMachine(machine, repair); };
    alert.append(repair);
    card.append(alert);
  }
  return card;
}

function machineRow(machine, part, entries) {
  const row = el("div", "mrow");
  const pending = entries.find(([, b]) => b.state === "pending");
  const cannot = part.why_not ? tr(part.why_not) : "";
  const wish = part.desired === true || part.desired === false ? part.desired : part.on;
  const bad = part.state === "unwell";
  const connected = entries.some(([, b]) => b.state === "approved");
  const online = machine.state === "online";
  const canMove = Boolean(machine.reported) && online;
  const starting = canMove && part.desired === true && !connected && !bad && !cannot;
  const stopping = canMove && wish === false && (connected || part.on);
  const working = starting || stopping;
  if (pending || working) row.classList.add("pending");
  row.append(el("span", "mdot" + (pending || working || bad || cannot ? " warn" : part.on ? " on" : "")));
  row.append(el("span", "name", deps.PART_LABEL[part.channel] || tr(part.label || part.name)));
  if (entries.length > 1) row.append(el("span", "pin", "×" + entries.length));
  const entry = entries[0] && entries[0][1];
  const head = entry && (entry.ui || []).find(c => c.head && c.kind === "label");
  const now = entry && entry.state === "approved" && head ? tr(String(truth(entry, head) ?? "")) : "";
  const label = pending ? deps.PART_STATE.pending
    : bad && part.why ? tr("error")
    : cannot ? cannot
    : !online ? tr("away")
    : starting ? tr("starting")
    : stopping ? tr("stopping")
    : now || (part.on ? tr("on") : tr("off"));
  const state = el("span", "state" + (bad && part.why ? " why" : ""));
  state.append(el("span", "said", label));
  if (label) state.title = label;
  if (working && !pending && !bad && !cannot) state.prepend(el("i", "spin"));
  row.append(state);

  const end = el("span", "end");
  if (pending) {
    const yes = el("button", "mini yes", "✓");
    const no = el("button", "mini no", "✗");
    yes.type = "button";
    yes.title = tr("Approve");
    no.type = "button";
    no.title = tr("No");
    yes.onclick = ev => { ev.stopPropagation(); deps.partCall(pending[0], "approve", yes); };
    no.onclick = ev => { ev.stopPropagation(); deps.partCall(pending[0], "reject", no); };
    end.append(yes, no);
  } else {
    const sw = el("input", "mcsw");
    sw.type = "checkbox";
    sw.checked = wish;
    sw.disabled = !machine.reported || Boolean(cannot);
    sw.title = cannot || (wish ? tr("turn off") : tr("turn on"));
    sw.onclick = ev => ev.stopPropagation();
    sw.onchange = () => machineTurn(machine.name, part.name, sw.checked)
      .then(() => { loadMachines(); pollMachines(); })
      .catch(() => { sw.checked = !sw.checked; });
    end.append(sw);
  }
  row.append(end);
  if (entries.length) {
    row.title = [entries.map(([pid]) => pid).join(" · "), bad ? part.why : ""].filter(Boolean).join(" · ");
    row.onclick = () => deps.openPart(entries[0][0]);
  }
  return row;
}

export function drawFleet(all) {
  const box = $("bodies");
  if (deps.typingIn(box)) return;
  const byPid = new Map(all), used = new Set();
  const frag = document.createDocumentFragment();
  for (const machine of machineList) {
    const card = machineCard(machine);
    const parts = [...(machine.parts || [])].sort((a, b) =>
      (deps.PART_PLACE[a.channel] ?? 6) - (deps.PART_PLACE[b.channel] ?? 6));
    for (const part of parts) {
      const entries = (part.pids || []).map(pid => [pid, byPid.get(pid)]).filter(([, b]) => b);
      for (const [pid] of entries) used.add(pid);
      card.append(machineRow(machine, part, entries));
    }
    for (const [pid, b] of all) {
      if (used.has(pid)) continue;
      const belongs = (b.machine || (b.host ? `machine@${b.host}` : "")) === machine.pid;
      if (belongs) { card.append(deps.partRow(pid, b)); used.add(pid); }
    }
    frag.append(card);
  }
  const rest = all.filter(([pid]) => !used.has(pid));
  if (rest.length) {
    const first = frag.querySelector(".mcard");
    if (first) for (const [pid, b] of rest) first.append(deps.partRow(pid, b));
    else {
      const card = el("div", "mcard");
      const top = el("div", "mtop");
      top.append(el("span", "mdot on"), el("b", "mname", tr("this Mac")), el("span", "mstate", tr("online")));
      card.append(top);
      for (const [pid, b] of rest) card.append(deps.partRow(pid, b));
      frag.append(card);
    }
  }
  if (!machineList.length && !rest.length && !all.length)
    frag.append(el("p", "empty", tr("no part is connected")));
  box.replaceChildren(frag);
  $("machinecount").textContent = machineList.length ? String(machineList.length) : "";
}

export function initMachines() {
  on("machine", () => { loadMachines(); });
}
