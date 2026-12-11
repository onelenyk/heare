/**
 * The system log: one line per process event a part reported.
 *
 * The lines are the parts' own diagnostics; the conversation never comes
 * here. Labels are translated by the feature view, the clock by the page.
 */

import { el, LOCALE } from "/ui/core.js";

const LEVEL_CLASS = level =>
  "log-level lvl-" + String(level || "info").replace(/[^a-z]/g, "");

function when(epoch) {
  const at = Number(epoch);
  if (!at) return "";
  return new Date(at * 1000).toLocaleTimeString(LOCALE, {
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
}

function row(line, labels, levels) {
  const li = el("li", "log-line");
  const at = when(line.at);
  if (at) li.append(el("span", "log-time", at));
  li.append(el("span", "log-part", String(line.part || "—")));
  const level = String(line.level || "info");
  li.append(el("span", LEVEL_CLASS(level), levels[level] || level));
  li.append(el("span", "log-kind", String(line.kind || "event")));
  li.append(el("span", "log-message", String(line.message || "")));
  return li;
}

function draw(host, feature, ctx) {
  host.replaceChildren();
  const lines = Array.isArray(feature && feature.logs) ? feature.logs : [];
  const labels = (feature && feature.labels) || {};
  const levels = (feature && feature.levels) || {};
  if (!lines.length) {
    host.append(el("p", "feat-note", (feature && feature.empty) || ""));
    return;
  }
  const list = el("ul", "log-list");
  for (const line of lines) list.append(row(line, labels, levels));
  host.append(list);
  const clear = el("button", "ctrlbtn log-clear", labels.clear || "Clear");
  clear.type = "button";
  clear.onclick = () => ctx.act("clear", true);
  host.append(clear);
}

export function mount(host, ctx) {
  draw(host, ctx.feature, ctx);
}

export function update(host, feature, ctx) {
  draw(host, feature, ctx);
}
