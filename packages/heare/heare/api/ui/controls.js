import { el, tr } from "./core.js";

let defaultAct = () => Promise.resolve();
export function setControlSender(fn) {
  defaultAct = fn;
}

export const truth = (b, c) =>
  b.values && Object.prototype.hasOwnProperty.call(b.values, c.name) ? b.values[c.name] : c.value;

// A part's terminal is redrawn on every report: where the person scrolled
// to is kept, and the newest line is followed while they are at the bottom.
const termScroll = {};
// Each line is coloured by how it starts, which is all the hands say of it.
const TERM_LINES = [
  [/^\d\d:\d\d › /, "t-ask"], [/^\$ |^• /, "t-cmd"], [/^(агент|agent): /, "t-said"],
  [/^──/, "t-sep"], [/^\s*✓ /, "t-auto"], [/^\s*\? /, "t-q"], [/^\s*(✗|■)/, "t-bad"], [/^⋯/, "t-run"],
  [/^\s/, "t-out"],
];

export function terminalView(pid, text) {
  const pre = el("pre", "pterm");
  for (const line of text.split("\n")) {
    const found = TERM_LINES.find(([re]) => re.test(line));
    pre.append(el("span", found ? found[1] : "", line), "\n");
  }
  const was = termScroll[pid];
  pre.onscroll = () => {
    termScroll[pid] = {
      top: pre.scrollTop,
      bottom: pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 4,
    };
  };
  requestAnimationFrame(() => {
    pre.scrollTop = !was || was.bottom ? pre.scrollHeight : was.top;
  });
  return pre;
}

export function controlsFor(pid, b, group = "", act = null) {
  const list = (Array.isArray(b.ui) ? b.ui : []).filter(c => (c.group || "") === group);
  if (b.state !== "approved" || !list.length) return null;
  const grid = el("div", "keys"), extra = el("div", "actions"), facts = el("p", "pfacts");
  const send = act || ((name, value) => defaultAct(pid, name, value));
  const shown = (c, value) => (c.unit != null ? `${value} ${tr(c.unit)}` : Math.round(Number(value) * 100) + "%");
  for (const c of list) {
    const value = truth(b, c);
    if (c.kind === "toggle") {
      const row = el("button", "swrow" + (value ? " on" : ""));
      row.type = "button";
      row.setAttribute("role", "switch");
      row.setAttribute("aria-checked", String(Boolean(value)));
      row.title = value ? tr("on") : tr("off");
      row.append(el("span", "", tr(c.label || c.name)), el("i", "sw"));
      row.onclick = () => send(c.name, !value);
      grid.append(row);
    } else if (c.kind === "slider") {
      const row = el("div", "vol"), range = el("input");
      range.type = "range";
      range.min = c.min ?? 0;
      range.max = c.max ?? 1;
      range.step = c.step ?? 0.05;
      range.value = value;
      const pct = el("span", "", shown(c, value));
      range.oninput = () => { pct.textContent = shown(c, range.value); };
      range.onchange = () => send(c.name, Number(range.value));
      row.append(el("span", "", tr(c.label || c.name)), range, pct);
      grid.append(row);
    } else if (c.kind === "choice") {
      const row = el("div", "vol"), pick = el("select");
      for (const o of c.options || []) {
        const option = el("option", "", tr(o.label || o.value));
        option.value = o.value;
        pick.append(option);
      }
      pick.value = value;
      pick.onchange = () => send(c.name, pick.value);
      row.append(el("span", "", tr(c.label || c.name)), pick, el("span", ""));
      grid.append(row);
    } else if (c.kind === "text") {
      const row = el("div", "vol"), field = el("input");
      field.value = value ?? "";
      field.placeholder = tr(c.hint || "");
      field.autocomplete = "off";
      field.spellcheck = false;
      field.onchange = () => send(c.name, field.value.trim());
      row.append(el("span", "", tr(c.label || c.name)), field, el("span", ""));
      grid.append(row);
    } else if (c.kind === "secret") {
      const row = el("div", "vol"), field = el("input");
      field.type = "password";
      field.value = value ?? "";
      field.placeholder = tr(c.hint || "");
      field.autocomplete = "off";
      field.spellcheck = false;
      field.onchange = () => send(c.name, field.value);
      row.append(el("span", "", tr(c.label || c.name)), field, el("span", ""));
      grid.append(row);
    } else if (c.kind === "label") {
      if (c.head) continue;
      if (group) {
        const row = el("div", "vol");
        row.append(el("span", "", tr(c.label || c.name)), el("b", "", tr(String(value ?? ""))), el("span", ""));
        grid.append(row);
      } else {
        if (facts.childNodes.length) facts.append(" · ");
        facts.append(tr(c.label || c.name) + " ", el("b", "", tr(String(value ?? "—"))));
      }
    } else if (c.kind === "button") {
      const push = el("button", "mini" + (c.action === "stop" ? " yes" : ""), tr(c.label || c.name));
      push.onclick = () => send(c.name, true);
      extra.append(push);
    } else if (c.kind === "log") {
      if (value) grid.append(el("pre", "plog", String(value)));
    } else if (c.kind === "terminal") {
      if (value) grid.append(terminalView(pid, String(value)));
    }
  }
  const box = el("div", "part-controls");
  if (grid.childElementCount) box.append(grid);
  if (facts.childNodes.length) box.append(facts);
  if (extra.childElementCount) box.append(extra);
  return box.childElementCount ? box : null;
}
