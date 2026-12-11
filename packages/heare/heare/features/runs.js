/**
 * The run tree: one branch per child the brain spawned, newest first.
 *
 * Labels for roles and states come from the feature view; the file count
 * and clock are said by the page's own catalog.
 */

import { el, LOCALE, trn } from "/ui/core.js";

const stateClass = state =>
  "run-" + String(state || "").toLowerCase().replace(/[^a-z-]/g, "");

function when(epoch) {
  const at = Number(epoch);
  if (!at) return "";
  return new Date(at * 1000).toLocaleTimeString(LOCALE, {
    hour: "2-digit", minute: "2-digit",
  });
}

function row(node, labels) {
  const li = el("li", "run");
  const head = el("div", "run-head");
  head.append(el("span", "run-role", node.role_label || node.role));
  head.append(el("span", "run-state " + stateClass(node.state),
    node.state_label || node.state));
  const at = when(node.at);
  if (at) head.append(el("span", "run-at", at));
  li.append(head);

  const meta = [];
  if (node.workspace && node.role !== "orchestrator") meta.push(node.workspace);
  if (node.files) meta.push(trn(node.files, "{n} file", "{n} files"));
  if (node.cost) meta.push(`$${Number(node.cost).toFixed(4)}`);
  if (node.model) meta.push(node.model);
  if (meta.length) li.append(el("div", "run-meta", meta.join(" · ")));
  if (node.summary) li.append(el("p", "run-summary", node.summary));
  if (node.step) {
    li.append(el("div", "run-step", `${labels.step || "step"}: ${node.step}`));
  }
  const plan = Array.isArray(node.plan) ? node.plan : [];
  if (plan.length) {
    li.append(el("div", "run-plan-head", labels.plan || "plan"));
    const list = el("ol", "run-plan");
    for (const item of plan) {
      list.append(el("li", "run-plan-" + String(item.status || "open"), item.content));
    }
    li.append(list);
  }

  const kids = Array.isArray(node.children) ? node.children : [];
  if (kids.length) {
    const sub = el("ul", "run-tree");
    for (const kid of kids) sub.append(row(kid, labels));
    li.append(sub);
  }
  return li;
}

function draw(host, feature) {
  host.replaceChildren();
  const runs = Array.isArray(feature && feature.runs) ? feature.runs : [];
  if (!runs.length) {
    host.append(el("p", "feat-note", (feature && feature.empty) || ""));
    return;
  }
  const labels = (feature && feature.labels) || {};
  const list = el("ul", "run-tree");
  for (const node of runs) list.append(row(node, labels));
  host.append(list);
}

export function mount(host, ctx) {
  draw(host, ctx.feature);
}

export function update(host, feature) {
  draw(host, feature);
}
