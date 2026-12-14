/**
 * Jobs list: scheduled tasks, reminders, and background automations.
 */

import { el, LOCALE, tr } from "/ui/core.js";

function formatWhen(value) {
  if (value === null || value === undefined || value === "") return "";
  if (typeof value === "number" || /^\d+(\.\d+)?$/.test(String(value))) {
    const num = Number(value);
    if (!num) return "";
    const ms = num < 1e12 ? num * 1000 : num;
    return new Date(ms).toLocaleString(LOCALE, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }
  return String(value);
}

function jobMode(job) {
  if (job.has_script) return { key: "script", label: tr("script") };
  if (job.no_agent) return { key: "direct", label: tr("direct") };
  return { key: "agent", label: tr("agent") };
}

function statusClass(status) {
  const s = String(status || "").toLowerCase();
  if (s === "ok" || s === "done" || s === "success") return "job-status-ok";
  if (s === "error" || s === "failed" || s === "fail") return "job-status-bad";
  if (s === "running") return "job-status-run";
  return "";
}

function makeButton(label, className, onClick) {
  const btn = el("button", className, label);
  btn.type = "button";
  btn.onclick = onClick;
  return btn;
}

function jobRow(job, ctx) {
  const li = el("li", "job-item" + (job.enabled ? "" : " is-paused"));

  const head = el("div", "job-head");
  head.append(el("span", "job-name", job.name || job.id));

  const statePill = el(
    "span",
    "job-pill " + (job.enabled ? "job-enabled" : "job-paused"),
    job.enabled ? tr("active") : tr("paused"),
  );
  head.append(statePill);

  const mode = jobMode(job);
  head.append(el("span", "job-mode mode-" + mode.key, mode.label));

  if (job.schedule) {
    head.append(el("span", "job-sched", job.schedule));
  }
  li.append(head);

  const metaParts = [];
  const nextAt = formatWhen(job.next_run_at);
  if (nextAt) metaParts.push(tr("next: {when}").replace("{when}", nextAt));
  if (job.last_status) {
    metaParts.push(tr("last: {status}").replace("{status}", String(job.last_status)));
  }
  if (metaParts.length) {
    const meta = el("div", "job-meta " + statusClass(job.last_status), metaParts.join(" · "));
    li.append(meta);
  }

  if (job.last_error) {
    li.append(el("div", "job-error", String(job.last_error)));
  }

  const actions = el("div", "job-actions");
  actions.append(
    makeButton(tr("Run"), "ctrlbtn job-btn", () => ctx.act("run", job.id)),
  );
  actions.append(
    makeButton(
      job.enabled ? tr("Pause") : tr("Resume"),
      "ctrlbtn job-btn",
      () => ctx.act(job.enabled ? "pause" : "resume", job.id),
    ),
  );
  actions.append(
    makeButton(tr("Delete"), "ctrlbtn job-btn job-btn-del", () => ctx.act("remove", job.id)),
  );
  li.append(actions);

  return li;
}

function draw(host, feature, ctx) {
  host.replaceChildren();
  const jobs = Array.isArray(feature && feature.jobs) ? feature.jobs : [];
  if (!jobs.length) {
    host.append(el("p", "feat-note", (feature && feature.empty) || tr("no jobs yet")));
    return;
  }
  const list = el("ul", "job-list");
  for (const job of jobs) list.append(jobRow(job, ctx));
  host.append(list);
}

export function mount(host, ctx) {
  draw(host, ctx.feature, ctx);
}

export function update(host, feature, ctx) {
  draw(host, feature, ctx);
}
