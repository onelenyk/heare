/**
 * Jobs ledger: one dense row per scheduled task, actions on the right,
 * details under a click. A filter narrows by state instead of columns.
 */

import { el, LOCALE, tr } from "/ui/core.js";

let activeFilter = "all";
let openId = null;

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

function jobState(job) {
  const s = String(job.last_status || "").toLowerCase();
  if (s === "error" || s === "failed" || s === "fail") return "error";
  if (!job.enabled) return "paused";
  return "active";
}

function stateLabel(state) {
  if (state === "error") return tr("Error");
  if (state === "paused") return tr("Paused");
  return tr("Active");
}

function jobSummary(job) {
  return job.last_error ? String(job.last_error) : "";
}

function makeButton(label, className, onClick, title) {
  const btn = el("button", className, label);
  btn.type = "button";
  if (title) {
    btn.title = title;
    btn.setAttribute("aria-label", title);
  }
  btn.onclick = onClick;
  return btn;
}

function details(job, state) {
  const box = el("div", "job-details");
  if (job.last_error) {
    box.append(el("div", "job-detail-error", String(job.last_error)));
  }
  const bits = [job.id, stateLabel(state)];
  if (job.deliver) bits.push(String(job.deliver));
  if (job.last_run_at) bits.push(formatWhen(job.last_run_at));
  if (job.last_status) {
    bits.push(tr("last: {status}").replace("{status}", String(job.last_status)));
  }
  box.append(el("div", "job-detail-meta", bits.filter(Boolean).join(" · ")));
  return box;
}

function jobRow(job, state, feature, ctx, host) {
  const li = el("li", "job-item");
  const row = el("div", "job-row state-" + state + (job.enabled ? "" : " is-paused"));
  li.append(row);

  const dot = el("span", "job-dot dot-" + state);
  dot.title = stateLabel(state);
  row.append(dot);

  const open = el("button", "job-open");
  open.type = "button";
  const isOpen = openId === job.id;
  open.setAttribute("aria-expanded", isOpen ? "true" : "false");

  const nameLine = el("span", "job-name-line");
  nameLine.append(el("span", "job-name", job.name || job.id));
  const mode = jobMode(job);
  nameLine.append(el("span", "job-mode mode-" + mode.key, mode.label));
  open.append(nameLine);

  const summary = jobSummary(job);
  if (summary) open.append(el("span", "job-summary bad", summary));
  open.onclick = () => {
    openId = openId === job.id ? null : job.id;
    draw(host, feature, ctx);
  };
  row.append(open);

  const schedule = el("span", "job-col job-sched", job.schedule || "—");
  schedule.title = job.schedule || "";
  row.append(schedule);

  const nextAt = formatWhen(job.next_run_at);
  const next = el("span", "job-col job-next", nextAt || "—");
  if (nextAt) next.title = tr("next: {when}").replace("{when}", nextAt);
  row.append(next);

  const actions = el("div", "job-acts");
  actions.append(
    makeButton("▶", "job-icon", () => ctx.act("run", job.id), tr("Run")),
  );
  actions.append(
    makeButton(
      job.enabled ? "⏸" : "↻",
      "job-icon",
      () => ctx.act(job.enabled ? "pause" : "resume", job.id),
      job.enabled ? tr("Pause") : tr("Resume"),
    ),
  );
  actions.append(
    makeButton("✕", "job-icon job-icon-del", () => ctx.act("remove", job.id), tr("Delete")),
  );
  row.append(actions);

  if (isOpen) li.append(details(job, state));
  return li;
}

function counts(jobs) {
  const out = { all: jobs.length, active: 0, paused: 0, error: 0 };
  for (const job of jobs) out[jobState(job)] += 1;
  return out;
}

function toolbar(jobs, feature, ctx, host) {
  const bar = el("div", "job-bar");
  const seg = el("div", "job-segs");
  const n = counts(jobs);
  const filters = [
    ["all", tr("All"), n.all],
    ["active", tr("Active"), n.active],
    ["paused", tr("Paused"), n.paused],
    ["error", tr("Error"), n.error],
  ];
  for (const [key, label, count] of filters) {
    const btn = el("button", "job-seg" + (activeFilter === key ? " on" : ""));
    btn.type = "button";
    btn.append(el("span", "", label));
    if (count) btn.append(el("span", "job-seg-n", String(count)));
    btn.onclick = () => {
      activeFilter = key;
      draw(host, feature, ctx);
    };
    seg.append(btn);
  }
  bar.append(seg);
  return bar;
}

function headRow() {
  const hdr = el("div", "job-hdr");
  hdr.append(el("span", ""), el("span", "", tr("Name / Error")), el("span", "", tr("Schedule")),
    el("span", "", tr("Next")), el("span", "job-hdr-acts", tr("Actions")));
  return hdr;
}

function draw(host, feature, ctx) {
  if (!host) return;
  host.replaceChildren();
  const jobs = Array.isArray(feature && feature.jobs) ? feature.jobs : [];
  if (!jobs.length) {
    host.append(el("p", "feat-note", (feature && feature.empty) || tr("no jobs yet")));
    return;
  }
  host.append(toolbar(jobs, feature, ctx, host));
  const shown = jobs.filter(job => activeFilter === "all" || jobState(job) === activeFilter);
  if (!shown.length) {
    host.append(el("p", "feat-note", tr("No matching jobs")));
    return;
  }
  const table = el("div", "job-table");
  table.append(headRow());
  const list = el("ul", "job-list");
  for (const job of shown) {
    list.append(jobRow(job, jobState(job), feature, ctx, host));
  }
  table.append(list);
  host.append(table);
}

export function mount(host, ctx) {
  draw(host, ctx.feature, ctx);
}

export function update(host, feature, ctx) {
  draw(host, feature, ctx);
}
