/**
 * Runs master-detail: a compact list of every run on the left, the selected
 * run's full result on the right. Children keep their place under a parent.
 */

import { el, LOCALE, tr, trn } from "/ui/core.js";
import { renderMarkdown } from "/ui/markdown.js";

let selectedId = null;
let activeFilter = "all";

const stateClass = state =>
  "run-" + String(state || "").toLowerCase().replace(/[^a-z-]/g, "");

function when(epoch) {
  const at = Number(epoch);
  if (!at) return "";
  return new Date(at * 1000).toLocaleString(LOCALE, {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

function plainPreview(text) {
  return String(text || "")
    .replace(/[#*_`>]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function flatten(roots, out = [], depth = 0) {
  for (const node of roots) {
    out.push({ node, depth });
    const kids = Array.isArray(node.children) ? node.children : [];
    if (kids.length) flatten(kids, out, depth + 1);
  }
  return out;
}

function matches(entry) {
  if (activeFilter === "running") {
    return entry.node.state === "running" || entry.node.state === "queued";
  }
  if (activeFilter === "failed") return entry.node.state === "failed";
  return true;
}

function counts(entries) {
  const out = { all: entries.length, running: 0, failed: 0 };
  for (const entry of entries) {
    if (entry.node.state === "running" || entry.node.state === "queued") out.running += 1;
    if (entry.node.state === "failed") out.failed += 1;
  }
  return out;
}

function toolbar(entries, feature, host, ctx) {
  const bar = el("div", "run-bar");
  const seg = el("div", "run-segs");
  const n = counts(entries);
  const filters = [
    ["all", tr("All"), n.all],
    ["running", tr("Running"), n.running],
    ["failed", tr("Failed"), n.failed],
  ];
  for (const [key, label, count] of filters) {
    const btn = el("button", "run-seg" + (activeFilter === key ? " on" : ""));
    btn.type = "button";
    btn.append(el("span", "", label));
    if (count) btn.append(el("span", "run-seg-n", String(count)));
    btn.onclick = () => {
      activeFilter = key;
      draw(host, feature, ctx);
    };
    seg.append(btn);
  }
  bar.append(seg);
  return bar;
}

function listItem(entry, selected, feature, host, ctx) {
  const node = entry.node;
  const btn = el("button", "run-item" + (selected ? " on" : ""));
  btn.type = "button";
  if (selected) btn.setAttribute("aria-current", "true");
  btn.style.paddingLeft = 9 + entry.depth * 14 + "px";
  btn.onclick = () => {
    selectedId = node.id;
    draw(host, feature, ctx);
  };

  const top = el("div", "run-item-top");
  if (entry.depth > 0) top.append(el("span", "run-branch", "↳"));
  const dot = el("span", "run-dot " + stateClass(node.state));
  dot.title = node.state_label || node.state || "";
  top.append(dot);
  top.append(el("span", "run-item-role", node.role_label || node.role || ""));
  top.append(el("span", "run-item-state " + stateClass(node.state),
    node.state_label || node.state || ""));
  const at = when(node.at);
  if (at) top.append(el("span", "run-item-at", at));
  btn.append(top);

  const preview = plainPreview(node.summary);
  btn.append(el("span", "run-item-preview", preview || "—"));
  return btn;
}

function inspector(entry) {
  const node = entry.node;
  const box = el("div", "run-inspector");
  if (!node) {
    box.append(el("p", "feat-note", tr("No summary")));
    return box;
  }
  const head = el("div", "run-insp-head");
  head.append(el("b", "run-insp-role", node.role_label || node.role || ""));
  head.append(el("span", "run-state " + stateClass(node.state),
    node.state_label || node.state || ""));
  if (node.workspace) head.append(el("span", "run-insp-workspace", String(node.workspace)));
  box.append(head);

  const meta = [];
  if (node.model) meta.push(String(node.model));
  if (node.files) meta.push(trn(node.files, "{n} file", "{n} files"));
  const at = when(node.at);
  if (at) meta.push(at);
  if (node.id) meta.push(String(node.id));
  if (meta.length) box.append(el("div", "run-insp-meta", meta.join(" · ")));

  if (node.summary) {
    const sum = el("div", "run-insp-summary");
    sum.innerHTML = renderMarkdown(node.summary, {copyLabel: tr("Copy")});
    box.append(sum);
  } else {
    box.append(el("p", "feat-note", tr("No summary")));
  }
  return box;
}

function draw(host, feature, ctx) {
  if (!host) return;
  host.replaceChildren();
  const roots = Array.isArray(feature && feature.runs) ? feature.runs : [];
  if (!roots.length) {
    host.append(el("p", "feat-note", (feature && feature.empty) || ""));
    return;
  }
  const entries = flatten(roots);
  host.append(toolbar(entries, feature, host, ctx));
  const shown = entries.filter(matches);
  if (!shown.length) {
    host.append(el("p", "feat-note", tr("No matching runs")));
    return;
  }
  if (!shown.some(entry => entry.node.id === selectedId)) {
    selectedId = shown[0].node.id;
  }
  const current = shown.find(entry => entry.node.id === selectedId) || shown[0];

  const split = el("div", "run-split");
  const listPane = el("div", "run-list-pane");
  for (const entry of shown) {
    listPane.append(listItem(entry, entry.node.id === selectedId, feature, host, ctx));
  }
  split.append(listPane, inspector(current));
  host.append(split);
}

export function mount(host, ctx) {
  draw(host, ctx.feature, ctx);
}

export function update(host, feature, ctx) {
  draw(host, feature, ctx);
}
