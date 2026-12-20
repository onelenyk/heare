/**
 * System logs master-detail: a scannable event list on the left, the full
 * line on the right. Noise filters hide routine levels instead of columns.
 */

import { el, LOCALE, tr } from "/ui/core.js";

let selectedKey = null;
let activeFilter = "all";

const LEVEL_CLASS = level =>
  "log-level lvl-" + String(level || "info").replace(/[^a-z]/g, "");

function when(epoch) {
  const at = Number(epoch);
  if (!at) return "";
  return new Date(at * 1000).toLocaleTimeString(LOCALE, {
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
}

function whenFull(epoch) {
  const at = Number(epoch);
  if (!at) return "";
  return new Date(at * 1000).toLocaleString(LOCALE, {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
}

function lineKey(line) {
  return [line.at, line.part, line.kind, line.level, line.message].join("|");
}

function plainPreview(text) {
  return String(text || "").replace(/\s+/g, " ").trim();
}

function levelOf(line) {
  return String(line.level || "info").toLowerCase();
}

function matches(line) {
  const level = levelOf(line);
  if (activeFilter === "warn") return level === "warning" || level === "error";
  if (activeFilter === "error") return level === "error";
  return true;
}

function counts(lines) {
  const out = { all: lines.length, warn: 0, error: 0 };
  for (const line of lines) {
    const level = levelOf(line);
    if (level === "warning" || level === "error") out.warn += 1;
    if (level === "error") out.error += 1;
  }
  return out;
}

function toolbar(lines, labels, levels, feature, host, ctx) {
  const bar = el("div", "log-bar");
  const seg = el("div", "log-segs");
  const n = counts(lines);
  const filters = [
    ["all", tr("All"), n.all],
    ["warn", tr("Warnings"), n.warn],
    ["error", tr("Errors"), n.error],
  ];
  for (const [key, label, count] of filters) {
    const btn = el("button", "log-seg" + (activeFilter === key ? " on" : ""));
    btn.type = "button";
    btn.append(el("span", "", label));
    if (count) btn.append(el("span", "log-seg-n", String(count)));
    btn.onclick = () => {
      activeFilter = key;
      draw(host, feature, ctx);
    };
    seg.append(btn);
  }
  bar.append(seg);

  const clear = el("button", "ctrlbtn log-clear", labels.clear || tr("Clear"));
  clear.type = "button";
  clear.onclick = () => ctx.act("clear", true);
  bar.append(clear);
  return bar;
}

function listItem(line, key, selected, labels, levels, feature, host, ctx) {
  const btn = el("button", "log-item" + (selected ? " on" : ""));
  btn.type = "button";
  if (selected) btn.setAttribute("aria-current", "true");
  btn.onclick = () => {
    selectedKey = key;
    draw(host, feature, ctx);
  };

  const level = levelOf(line);
  const top = el("div", "log-item-top");
  top.append(el("span", "log-dot " + LEVEL_CLASS(level)));
  top.append(el("span", "log-item-part", String(line.part || "—")));
  top.append(el("span", "log-item-lvl " + LEVEL_CLASS(level), levels[level] || level));
  const at = when(line.at);
  if (at) top.append(el("span", "log-item-at", at));
  btn.append(top);
  btn.append(el("span", "log-item-preview", plainPreview(line.message) || "—"));
  return btn;
}

function inspector(line, labels, levels) {
  const box = el("div", "log-inspector");
  if (!line) return box;
  const level = levelOf(line);
  const head = el("div", "log-insp-head");
  head.append(el("b", "log-insp-part", String(line.part || "—")));
  head.append(el("span", "log-level " + LEVEL_CLASS(level), levels[level] || level));
  if (line.kind) head.append(el("span", "log-insp-kind", String(line.kind)));
  box.append(head);

  const meta = [];
  const fullAt = whenFull(line.at);
  if (fullAt) meta.push(fullAt);
  if (labels.kind && line.kind) meta.push(`${labels.kind}: ${line.kind}`);
  if (labels.part && line.part) meta.push(`${labels.part}: ${line.part}`);
  if (labels.level) meta.push(`${labels.level}: ${levels[level] || level}`);
  if (meta.length) box.append(el("div", "log-insp-meta", meta.join(" · ")));

  box.append(el("div", "log-insp-message", String(line.message || "")));
  return box;
}

function draw(host, feature, ctx) {
  if (!host) return;
  host.replaceChildren();
  const lines = Array.isArray(feature && feature.logs) ? feature.logs : [];
  const labels = (feature && feature.labels) || {};
  const levels = (feature && feature.levels) || {};
  if (!lines.length) {
    selectedKey = null;
    host.append(el("p", "feat-note", (feature && feature.empty) || ""));
    return;
  }
  host.append(toolbar(lines, labels, levels, feature, host, ctx));
  const shown = lines.filter(matches);
  if (!shown.length) {
    host.append(el("p", "feat-note", tr("No matching logs")));
    return;
  }
  const keyed = shown.map(line => ({ line, key: lineKey(line) }));
  if (!keyed.some(item => item.key === selectedKey)) {
    selectedKey = keyed[0].key;
  }
  const current = keyed.find(item => item.key === selectedKey) || keyed[0];

  const split = el("div", "log-split");
  const listPane = el("div", "log-list-pane");
  for (const item of keyed) {
    listPane.append(listItem(item.line, item.key, item.key === selectedKey,
      labels, levels, feature, host, ctx));
  }
  split.append(listPane, inspector(current.line, labels, levels));
  host.append(split);
}

export function mount(host, ctx) {
  draw(host, ctx.feature, ctx);
}

export function update(host, feature, ctx) {
  draw(host, feature, ctx);
}
