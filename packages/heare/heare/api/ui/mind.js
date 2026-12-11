import { $, LOCALE, api, el, on, tr, trn } from "./core.js";

let deps = {
  openMemory: () => {},
  closeSheet: () => {},
};

export function configureMind(next) {
  deps = {...deps, ...next};
}

let mind = null, mindOpen = false, mindTimer = null, mindSeq = 0;
let mindTab = "facts", mindJournalSeq = 0, mindSearchSeq = 0;
const mindDirty = {user: false, threads: false, goals: false};
const MIND_PROFILE = ["user", "threads", "goals"];
const MIND_TABS = ["facts", "reminders", "journal", "search", "hearing", "profile", "sources", "backups"];
const MIND_SOURCE = {
  legacy: tr("from the old memory"),
  consolidated: tr("from words"),
  user_confirmed: tr("you confirmed"),
  user_said: tr("you said"),
  model_inferred: tr("the review's conclusion"),
  tool_output: tr("from a tool"),
};

const mindSource = v => MIND_SOURCE[v] || (v ? String(v) : "—");
const mindDate = sec => {
  const d = new Date(Number(sec) * 1000);
  return Number.isFinite(d.getTime())
    ? d.toLocaleDateString(LOCALE, {day: "2-digit", month: "2-digit", year: "numeric"})
    : "—";
};
const mindTime = sec => {
  const d = new Date(Number(sec) * 1000);
  return Number.isFinite(d.getTime())
    ? d.toLocaleString(LOCALE, {day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit"})
    : "—";
};
const mindIn = sec => {
  const diff = Number(sec) - Date.now() / 1000;
  if (!Number.isFinite(diff)) return "";
  if (diff <= 0) return tr("overdue");
  if (diff < 60) return tr("in less than a minute");
  if (diff < 3600) return tr("in {m} min", {m: Math.round(diff / 60)});
  if (diff < 86400) return tr("in {h} h", {h: Math.round(diff / 3600)});
  return tr("in {d} d", {d: Math.round(diff / 86400)});
};
const mindReview = v => {
  if (!v) return tr("not yet");
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(v));
  return m ? m[3] + "." + m[2] : String(v);
};
const mindStamp = v => {
  if (!v) return "—";
  const d = new Date(v);
  return Number.isFinite(d.getTime())
    ? d.toLocaleString(LOCALE, {day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit"})
    : "—";
};

function mindPaintSummary(d) {
  const c = (d && d.counts) || {};
  $("mind-pending").textContent = c.pending != null ? c.pending : "—";
  $("mind-pending").className = c.pending ? "warn" : "";
  if ($("mind-pend-dot")) $("mind-pend-dot").hidden = !c.pending;
  $("mind-confirmed").textContent = c.confirmed != null ? c.confirmed : "—";
  $("mind-reminders").textContent = c.reminders != null ? c.reminders : "—";
  $("mind-review").textContent = d ? mindReview(d.review && d.review.last) : "—";
}
export function mindSummary() {
  return api("mind").then(d => { mind = d; mindPaintSummary(d); }).catch(() => {});
}
function mindChips(d) {
  const c = (d && d.counts) || {};
  const chip = (label, value) => {
    const e = el("span", "mind-chip");
    e.append(document.createTextNode(label + " "), el("b", "", value == null ? "—" : String(value)));
    return e;
  };
  $("mind-chips").replaceChildren(
    chip(tr("awaiting a decision"), c.pending),
    chip(tr("facts"), c.confirmed),
    chip(tr("reminders"), c.reminders),
    chip(tr("review"), mindReview(d && d.review && d.review.last)),
    chip(tr("consolidated"), mindStamp(d && d.consolidation && d.consolidation.last)),
  );
}

function mindSec(title, count) {
  const e = el("div", "mind-sec");
  e.append(el("b", "", title));
  if (count != null) e.append(el("span", "", String(count)));
  return e;
}
// A step that cannot be undone asks on the button itself: the second click
// does it. window.confirm is not shown in the app's window — it answers «no»
// in silence, and «Забути» did nothing there (24 October).
function twice(button, asking, run) {
  const label = button.textContent;
  let armed = null;
  button.onclick = () => {
    if (armed) { clearTimeout(armed); armed = null; button.textContent = label; run(); return; }
    button.textContent = asking;
    armed = setTimeout(() => { armed = null; button.textContent = label; }, 4000);
  };
}
function mindAction(button, path, opts, err) {
  button.disabled = true;
  err.textContent = "";
  api(path, opts)
    .then(() => { mindLoad(true); mindSummary(); })
    .catch(() => { button.disabled = false; err.textContent = tr("failed — try again"); });
}
function mindFact(f, pending) {
  const card = el("div", "mind-fact" + (pending ? " pending" : ""));
  card.append(el("p", "", f.text || ""));
  const meta = el("div", "mind-meta");
  meta.append(el("span", "", mindSource(f.source)));
  if (typeof f.confidence === "number") meta.append(el("span", "", tr("confidence {p}%", {p: Math.round(f.confidence * 100)})));
  const at = f.valid_from || f.created_at;
  if (at) meta.append(el("span", "", mindDate(at)));
  card.append(meta);
  const actions = el("div", "mind-actions");
  const err = el("span", "mind-err", "");
  if (pending) {
    const yes = el("button", "mini yes", tr("Confirm"));
    yes.type = "button";
    yes.onclick = () => mindAction(yes, "mind/facts/" + f.id + "/confirm", {method: "POST"}, err);
    const no = el("button", "mini", tr("Reject"));
    no.type = "button";
    no.onclick = () => mindAction(no, "mind/facts/" + f.id + "/reject", {method: "POST"}, err);
    actions.append(yes, no, err);
  } else {
    const forget = el("button", "mini", tr("Forget"));
    forget.type = "button";
    twice(forget, tr("Forget for sure?"),
          () => mindAction(forget, "mind/facts/" + f.id + "/reject", {method: "POST"}, err));
    actions.append(forget, err);
  }
  card.append(actions);
  return card;
}
function mindFacts(d) {
  const facts = (d && d.facts) || {};
  const pending = facts.pending || [], confirmed = facts.confirmed || [];
  const box = $("mind-panel-facts");
  box.replaceChildren(mindSec(tr("Awaiting a decision"), pending.length));
  if (!pending.length) box.append(el("p", "mind-empty", tr("nothing awaits a decision.")));
  else for (const f of pending) box.append(mindFact(f, true));
  box.append(mindSec(tr("Settled facts"), confirmed.length));
  if (!confirmed.length) box.append(el("p", "mind-empty", tr("no settled facts yet.")));
  else for (const f of confirmed) box.append(mindFact(f, false));
}
function mindReminder(r) {
  const card = el("div", "mind-reminder");
  card.append(el("p", "", r.what || ""));
  const meta = el("div", "mind-meta");
  if (r.not_before) {
    meta.append(el("span", "", mindTime(r.not_before)));
    meta.append(el("span", "", mindIn(r.not_before)));
  }
  card.append(meta);
  const actions = el("div", "mind-actions");
  const err = el("span", "mind-err", "");
  const cancel = el("button", "mini", tr("Cancel"));
  cancel.type = "button";
  cancel.onclick = () => mindAction(cancel, "mind/reminders/" + r.id + "/cancel", {method: "POST"}, err);
  actions.append(cancel, err);
  card.append(actions);
  return card;
}
function mindReminders(d) {
  const list = (d && d.reminders) || [];
  const box = $("mind-panel-reminders");
  box.replaceChildren(mindSec(tr("Reminders"), list.length));
  if (!list.length) {
    const empty = el("div", "mind-empty");
    empty.append(el("p", "", tr("nothing to remind.")));
    empty.append(el("p", "", tr("say «remind me…», and it will appear here.")));
    box.append(empty);
    return;
  }
  for (const r of list) box.append(mindReminder(r));
}
function mindCount(key, limit) {
  const ta = $("mind-profile-" + key), out = $("mind-count-" + key);
  if (!ta || !out) return;
  const n = ta.value.length;
  out.textContent = n + " / " + (limit == null ? "—" : limit);
  out.classList.toggle("over", limit != null && n > limit);
}
function mindProfile(d) {
  const p = (d && d.profile) || {};
  const blocks = p.blocks || {}, limits = p.limits || {};
  for (const key of MIND_PROFILE) {
    const ta = $("mind-profile-" + key);
    if (!ta) continue;
    const limit = limits[key];
    if (limit != null) ta.maxLength = limit;
    if (!mindDirty[key] && document.activeElement !== ta) ta.value = blocks[key] || "";
    mindCount(key, limit);
  }
}
/* One renderer for anything remembered: a journal entry, a search hit. It
   knows nothing about where the item came from — only its title, when it
   happened, what it says and the quiet tags beside it. */
function mindItem(item) {
  const row = el("div", "mind-item");
  const top = el("div", "mind-item-top");
  top.append(el("span", "mind-item-title", item.title || item.kind || "—"));
  if (item.kind) top.append(el("span", "mind-item-kind", String(item.kind)));
  top.append(el("span", "mind-item-time", mindStamp(item.at)));
  row.append(top);
  if (item.text) row.append(el("p", "mind-item-text", String(item.text)));
  const meta = (Array.isArray(item.meta) ? item.meta : []).filter(Boolean).map(String);
  if (meta.length) row.append(el("div", "mind-item-meta", meta.join(" · ")));
  return row;
}
const mindWhen = v => {
  const t = Date.parse(v);
  return Number.isFinite(t) ? t : -Infinity;
};
function mindJournalLoad() {
  if (!mindOpen) return;
  const box = $("mind-panel-journal");
  const seq = ++mindJournalSeq;
  if (!box.childElementCount) box.replaceChildren(el("p", "mind-empty", tr("reading the journal…")));
  api("mind/journal?limit=80").then(d => {
    if (seq !== mindJournalSeq || mindTab !== "journal") return;
    const items = ((d && d.items) || []).slice().sort((a, b) => mindWhen(b.at) - mindWhen(a.at));
    box.replaceChildren(mindSec(tr("Journal"), items.length));
    if (!items.length) { box.append(el("p", "mind-empty", tr("the journal is empty."))); return; }
    for (const item of items) {
      const row = mindItem(item);
      if (item.kind === "heard" || item.kind === "said") {
        const actions = el("div", "mind-actions");
        const err = el("span", "mind-err", "");
        const forget = el("button", "mini", tr("Forget"));
        forget.type = "button";
        forget.title = tr("It will be neither in the journal nor in search");
        twice(forget, tr("Forget for sure?"),
              () => mindAction(forget, "mind/journal/forget", {method: "POST", body: {ids: [item.id]}}, err));
        actions.append(forget, err);
        row.append(actions);
      }
      box.append(row);
    }
  }).catch(() => {
    if (seq !== mindJournalSeq || mindTab !== "journal") return;
    const fail = el("div", "mind-empty");
    fail.append(el("p", "mind-err", tr("could not read the journal.")));
    const retry = el("button", "mini", tr("Try again"));
    retry.type = "button";
    retry.onclick = () => mindJournalLoad();
    fail.append(retry);
    box.replaceChildren(mindSec(tr("Journal")), fail);
  });
}
/* ── «Слух»: what the ear heard, to hear again and mark ── */
let hearingSeq = 0, hearingAudio = null;
const HEAR_LABEL = {me: tr("to the assistant"), background: tr("background")};
function hearingPlay(button, pieces) {
  if (hearingAudio) { hearingAudio.pause(); const was = hearingAudio.button; hearingAudio = null;
    if (was) was.textContent = "▶"; if (was === button) return; }
  const queue = pieces.map(p => "/api/heard/" + p.name + ".wav");
  const audio = new Audio();
  hearingAudio = audio; audio.button = button;
  button.textContent = "■";
  const next = () => {
    if (hearingAudio !== audio || !queue.length) { if (hearingAudio === audio) { hearingAudio = null; button.textContent = "▶"; } return; }
    audio.src = queue.shift();
    audio.play().catch(() => { hearingAudio = null; button.textContent = "▶"; });
  };
  audio.onended = next;
  next();
}
function hearingMark(r, label, truth, err) {
  return api("heard/" + encodeURIComponent(r.turn), {method: "POST", body: {label, truth}})
    .then(() => hearingLoad())
    .catch(() => { err.textContent = tr("failed — try again"); });
}
function hearingRow(r) {
  const row = el("div", "mind-item hear-row" + (r.label ? " " + r.label : ""));
  const top = el("div", "mind-item-top");
  const play = el("button", "mini play", "▶");
  play.type = "button"; play.title = tr("listen"); play.setAttribute("aria-label", tr("listen"));
  play.onclick = () => hearingPlay(play, r.pieces);
  top.append(play);
  if (r.label) top.append(el("span", "mind-item-kind", HEAR_LABEL[r.label] || r.label));
  else if (r.dropped) top.append(el("span", "mind-item-kind", tr("dropped as made up")));
  top.append(el("span", "mind-item-time",
    mindTime(r.at) + " · " + tr("{s} s", {s: (r.ms / 1000).toFixed(1)}) + (r.pieces.length > 1 ? " · " + trn(r.pieces.length, "{n} piece", "{n} pieces") : "")));
  row.append(top);
  const heard = r.dropped ? r.pieces.map(p => p.text).join(" ") : r.text;
  if (r.truth && r.truth !== heard) {
    row.append(el("p", "was", heard || "—"));
    row.append(el("p", "mind-item-text", r.truth));
  } else {
    row.append(el("p", "mind-item-text" + (heard ? "" : " none"), heard || tr("nothing recognised")));
  }
  const actions = el("div", "mind-actions");
  const err = el("span", "mind-err", "");
  const right = el("button", "mini yes", r.dropped ? tr("It was me") : tr("Right"));
  right.type = "button";
  right.title = tr("said to the assistant, and recognised so");
  right.onclick = () => { right.disabled = true; hearingMark(r, "me", heard, err); };
  const fix = el("button", "mini", tr("Correct"));
  fix.type = "button";
  fix.onclick = () => {
    const form = el("form", "fix");
    const input = el("input");
    input.value = r.truth || heard || ""; input.setAttribute("aria-label", tr("what was really said"));
    input.placeholder = tr("what you really said");
    const save = el("button", "mini yes", tr("Save")); save.type = "submit";
    form.append(input, save);
    form.onsubmit = ev => { ev.preventDefault(); const t = input.value.trim();
      if (!t) { err.textContent = tr("write what was said"); return; }
      save.disabled = true; hearingMark(r, "me", t, err); };
    actions.replaceWith(form, actions);
    fix.disabled = true;
    input.focus();
  };
  const noise = el("button", "mini", tr("Background"));
  noise.type = "button";
  noise.title = tr("not to the assistant: TV, other people, silence");
  noise.onclick = () => { noise.disabled = true; hearingMark(r, "background", null, err); };
  actions.append(right, fix, noise, err);
  row.append(actions);
  return row;
}
function hearingLoad() {
  if (!mindOpen) return;
  const box = $("mind-panel-hearing");
  const seq = ++hearingSeq;
  if (!box.childElementCount) box.replaceChildren(el("p", "mind-empty", tr("reading the recordings…")));
  api("heard?limit=80").then(d => {
    if (seq !== hearingSeq || mindTab !== "hearing") return;
    const replies = (d && d.replies) || [];
    box.replaceChildren(mindSec(tr("What I heard"), tr("marked {done} of {all}", {done: d.marked || 0, all: d.total || 0})));
    box.append(el("p", "mind-empty", tr("Listen and mark: «Right» — said to me and heard so; «Correct» — what it really was; «Background» — not to me. The marks stay with the recording, so I can learn what to listen for.")));
    if (!replies.length) { box.append(el("p", "mind-empty", tr("no recordings yet — they appear as soon as I hear something."))); return; }
    for (const r of replies) box.append(hearingRow(r));
  }).catch(() => {
    if (seq !== hearingSeq || mindTab !== "hearing") return;
    const fail = el("div", "mind-empty");
    fail.append(el("p", "mind-err", tr("could not read the recordings.")));
    const retry = el("button", "mini", tr("Try again"));
    retry.type = "button"; retry.onclick = () => hearingLoad();
    fail.append(retry);
    box.replaceChildren(mindSec(tr("What I heard")), fail);
  });
}
/* ── «Копії»: the owner's memory in one file, and back ── */
let backupsSeq = 0;
const backupWhen = iso => {
  const d = new Date(iso);
  return Number.isFinite(d.getTime())
    ? d.toLocaleString(LOCALE, {day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit"})
    : "—";
};
function backupStatus(text, ok) {
  const s = $("backup-status");
  s.className = "mind-err" + (ok ? " ok" : "");
  s.textContent = text;
}
function backupRow(b) {
  const row = el("div", "mind-item backup-row");
  const top = el("div", "mind-item-top");
  top.append(el("span", "mind-item-time", b.made ? backupWhen(b.made) : b.name));
  if (b.broken) top.append(el("span", "mind-item-kind", tr("damaged")));
  else if (!b.sound) top.append(el("span", "mind-item-kind", tr("without sound")));
  top.append(el("span", "mind-item-time", tr("{mb} MB", {mb: (b.size / 1048576).toFixed(1)})));
  row.append(top);
  if (!b.broken) {
    const c = b.counts || {};
    row.append(el("p", "mind-item-text", [trn(c.facts || 0, "{n} fact", "{n} facts"),
      trn(c.days || 0, "{n} day of journal", "{n} days of journal"),
      trn(c.recordings || 0, "{n} recording", "{n} recordings"),
      trn(c.reminders || 0, "{n} reminder", "{n} reminders")].join(" · ")));
  }
  const actions = el("div", "mind-actions");
  const take = el("a", "mini", tr("Download"));
  take.href = "/api/backups/" + encodeURIComponent(b.name);
  take.setAttribute("download", b.name);
  actions.append(take);
  if (!b.broken) {
    const back = el("button", "mini", tr("Restore"));
    back.type = "button";
    back.title = tr("the current memory is set aside in backups/before-restore-…");
    twice(back, tr("Sure? I will set the current aside"), () => backupRestore(b, back));
    actions.append(back);
  }
  row.append(actions);
  return row;
}
function backupsLoad() {
  if (!mindOpen) return;
  const seq = ++backupsSeq;
  const list = $("backup-list");
  if (!list.childElementCount) list.replaceChildren(el("p", "mind-empty", tr("reading the backups…")));
  api("backups").then(d => {
    if (seq !== backupsSeq) return;
    const items = (d && d.backups) || [];
    list.replaceChildren(mindSec(tr("Backups"), items.length));
    if (!items.length) list.append(el("p", "mind-empty", tr("no backups yet — make the first with the button above.")));
    for (const b of items) list.append(backupRow(b));
    $("backup-folder").textContent = d && d.folder
      ? tr("kept in {folder}", {folder: d.folder}) +
        (d.external ? " · " + tr("a copy is also in {folder}", {folder: d.external}) : "")
      : "";
    const r = d && d.restored, note = $("backup-restored");
    note.hidden = !r;
    note.textContent = r ? tr("Restored {at} from the backup of {made}. What was there before is in backups/{aside}.", {at: backupWhen(r.at), made: backupWhen(r.made), aside: r.aside}) : "";
  }).catch(() => {
    if (seq !== backupsSeq) return;
    list.replaceChildren(el("p", "mind-err", tr("could not read the backups.")));
  });
}
function backupMake() {
  const button = $("backup-make");
  button.disabled = true;
  backupStatus(tr("making a backup…"), true);
  api("backups", {method: "POST", body: {sound: $("backup-sound").checked}})
    .then(b => {
      const mb = (b.size / 1048576).toFixed(1);
      if (b.external_error) backupStatus(tr("the backup is made: {mb} MB, but its copy outside did not: {why}", {mb, why: b.external_error}));
      else if (b.external) backupStatus(tr("done: {mb} MB · a copy is also kept at {path}", {mb, path: b.external.at}), true);
      else backupStatus(tr("done: {mb} MB", {mb}), true);
      backupsLoad();
    })
    .catch(() => backupStatus(tr("could not make a backup")))
    .finally(() => { button.disabled = false; });
}
function backupBring(ev) {
  const file = ev.target.files && ev.target.files[0];
  ev.target.value = "";
  if (!file) return;
  backupStatus(tr("checking {file}…", {file: file.name}), true);
  fetch("/api/backups/bring", {method: "POST", body: file, credentials: "same-origin",
                               headers: {"Content-Type": "application/zip"}})
    .then(r => r.ok ? r.json() : r.text().then(t => Promise.reject(t)))
    .then(() => { backupStatus(tr("the backup is brought in — it is in the list"), true); backupsLoad(); })
    .catch(why => backupStatus(tr("not taken: {why}", {why: typeof why === "string" && why ? why : tr("the file does not fit")})));
}
function backupRestore(b, button) {
  button.disabled = true;
  backupStatus(tr("putting the backup in place — the brain restarts…"), true);
  const asked = Date.now();
  // The page reloads when the brain comes back; it should open here again.
  try { sessionStorage.setItem("heare-restoring", "1"); } catch (_) {}
  api("backups/" + encodeURIComponent(b.name) + "/restore", {method: "POST"}).then(() => {
    let tries = 0;
    const wait = () => {
      if (++tries > 60) { backupStatus(tr("the brain did not come back within a minute — look at the app")); return; }
      setTimeout(() => api("backups").then(d => {
        const r = d && d.restored;
        if (!r || r.name !== b.name || new Date(r.at).getTime() < asked - 1000) return wait();
        backupStatus(tr("restored"), true);
        backupsLoad(); mindLoad(true); mindSummary();
      }).catch(wait), 1000);
    };
    wait();
  }).catch(why => { button.disabled = false; backupStatus(tr("not restored: {why}", {why: typeof why === "string" ? why : ""})); });
}
$("backup-make").onclick = backupMake;
$("backup-file").onchange = backupBring;
function mindSearchSubmit(ev) {
  ev.preventDefault();
  const q = $("mind-search-q").value.trim();
  const status = $("mind-search-status"), said = $("mind-search-said");
  const list = $("mind-search-results");
  if (!q) {
    status.className = "mind-search-status bad";
    status.textContent = tr("write what to recall.");
    return;
  }
  const seq = ++mindSearchSeq;
  status.className = "mind-search-status";
  status.textContent = tr("searching…");
  said.hidden = true;
  said.textContent = "";
  api("mind/search?q=" + encodeURIComponent(q)).then(d => {
    if (seq !== mindSearchSeq) return;
    status.className = "mind-search-status";
    status.textContent = "";
    const text = (d && d.said) || "";
    said.hidden = !text;
    said.textContent = text;
    const items = (d && d.items) || [];
    if (!items.length) { list.replaceChildren(el("p", "mind-empty", tr("I recall nothing."))); return; }
    list.replaceChildren(...items.map(mindItem));
  }).catch(() => {
    if (seq !== mindSearchSeq) return;
    status.className = "mind-search-status bad";
    status.textContent = tr("the search failed");
  });
}
export function mindShow(tab) {
  mindTab = tab;
  for (const t of MIND_TABS) {
    const on = t === tab;
    $("mind-tab-" + t).classList.toggle("on", on);
    $("mind-tab-" + t).setAttribute("aria-selected", on ? "true" : "false");
    $("mind-tab-" + t).tabIndex = on ? 0 : -1;
    $("mind-panel-" + t).hidden = !on;
  }
  if (tab === "profile" && mind) mindProfile(mind);
  if (tab === "journal") mindJournalLoad();
  if (tab === "hearing") hearingLoad();
  if (tab === "backups") backupsLoad();
  if (tab === "sources") sourcesLoad();
}
const sourceNotes = {};
const sourceRunning = {};
const sourceAbout = () => ({
  "claude-code": tr("Notes Claude Code keeps about you and your projects."),
  "engram": tr("Engram's records of your work with coding agents."),
  "claude-mem": tr("Observations claude-mem made during coding sessions."),
});
const sourceKinds = () => ({
  user: [tr("Who you are"), tr("Notes about you: role, habits, preferences.")],
  feedback: [tr("How you like to work"), tr("What you asked agents to do differently.")],
  decision: [tr("Your decisions"), tr("Choices you made and why.")],
});
function sourceImport(name, kind, n, busy) {
  const about = sourceKinds()[kind] || [kind, ""];
  const row = el("div", "source-row");
  const words = el("div", "source-words");
  words.append(el("strong", "", about[0]));
  if (about[1]) words.append(el("span", "", about[1]));
  const go = el("button", "btn", trn(n, "Import {n} note", "Import {n} notes"));
  go.type = "button";
  go.disabled = busy;
  go.onclick = () => { go.disabled = true; api(`mind/sources/${encodeURIComponent(name)}/import`, {method: "POST", body: {kinds: [kind]}}).catch(() => { go.disabled = false; }); };
  row.append(words, go);
  return row;
}
function sourceWorking(run) {
  const box = el("div", "source-working");
  box.append(el("strong", "", run.total ? tr("Importing: {done} of {total} notes", run) : tr("Importing: getting started")));
  box.append(el("span", "", tr("You can close this. It keeps going, and what it finds will wait under Facts.")));
  const bar = el("div", "source-bar");
  const fill = el("i");
  fill.style.width = run.total ? `${Math.round(run.done / run.total * 100)}%` : "4%";
  bar.append(fill);
  box.append(bar);
  return box;
}
function sourceBanner() {
  const running = Object.entries(sourceRunning);
  const line = $("imports-now");
  line.hidden = !running.length;
  line.textContent = running.map(([name, run]) => tr("Importing {name}: {done} of {total}", {name, done: run.done, total: run.total || "…"})).join(" · ");
}
function sourceUndo(s) {
  const row = el("div", "source-row undo");
  const words = el("div", "source-words");
  words.append(el("strong", "", trn(s.imported, "{n} fact came from here", "{n} facts came from here")));
  words.append(el("span", "", tr("Removes them from heare, even the ones you confirmed. {name} itself stays as it is.", {name: s.name})));
  const undo = el("button", "btn quiet", tr("Remove from heare"));
  undo.type = "button";
  undo.onclick = () => {
    if (!undo.dataset.sure) { undo.dataset.sure = "1"; undo.textContent = tr("Press again to remove"); return; }
    api(`mind/sources/${encodeURIComponent(s.name)}/undo`, {method: "POST"}).then(sourcesLoad).catch(() => {});
  };
  row.append(words, undo);
  return row;
}
async function sourcesLoad() {
  const list = await api("mind/sources").catch(() => []);
  for (const s of list) {
    if (s.running) sourceRunning[s.name] = s.running; else delete sourceRunning[s.name];
  }
  sourceBanner();
  const panel = $("mind-panel-sources");
  panel.replaceChildren(el("p", "mind-said", tr("Other tools keep notes too. Importing reads their notes and sends them to your model, {model}. Nothing is saved until you confirm it under Facts. The tools' own notes never change.", {model: $("model")?.textContent?.trim() || tr("the current model")})));
  for (const s of list) {
    const block = el("section", "mind-block");
    block.append(el("h3", "", s.name));
    if (sourceAbout()[s.name]) block.append(el("p", "mind-count", sourceAbout()[s.name]));
    if (!s.found) { block.append(el("p", "mind-count", tr("not on this machine"))); panel.append(block); continue; }
    block.append(el("p", "mind-count", tr("{n} records", {n: s.records})));
    const kinds = Object.entries(s.waiting);
    const run = sourceRunning[s.name];
    if (run) block.append(sourceWorking(run));
    kinds.forEach(([kind, n]) => block.append(sourceImport(s.name, kind, n, Boolean(run))));
    if (!kinds.length && !run) block.append(el("p", "mind-count", s.read ? trn(s.read, "All imported: {n} note read.", "All imported: {n} notes read.") : tr("Nothing to import: no notes here are about you.")));
    if (s.imported && !run) block.append(sourceUndo(s));
    if (sourceNotes[s.name] && !run) block.append(el("p", "mind-count", sourceNotes[s.name]));
    panel.append(block);
  }
}
export function sourceProgress(e) {
  if (e.finished) {
    delete sourceRunning[e.name];
    sourceNotes[e.name] = e.error ? tr("It stopped: {why}", {why: e.error}) : tr("Read {read}, found {added}", {read: e.read, added: e.added});
  } else sourceRunning[e.name] = {done: e.done, total: e.total};
  sourceBanner();
  if (mindTab === "sources" && mindOpen) sourcesLoad();
}
api("mind/sources").then(list => { list.forEach(s => { if (s.running) sourceRunning[s.name] = s.running; }); sourceBanner(); }).catch(() => {});
export function mindLoad(force) {
  if (!force && !mindOpen) return Promise.resolve();
  const seq = ++mindSeq;
  return api("mind").then(d => {
    if (seq !== mindSeq) return;
    mind = d;
    $("mind-status").textContent = "";
    $("mind-status").className = "mind-status";
    mindPaintSummary(d);
    mindChips(d);
    mindFacts(d);
    mindReminders(d);
    mindProfile(d);
    if (mindTab === "journal") mindJournalLoad();
  }).catch(() => {
    if (seq !== mindSeq) return;
    $("mind-status").textContent = tr("memory is unavailable now");
    $("mind-status").className = "mind-status bad";
  });
}
export function onOpenMemory() {
  mindOpen = true;
  mindLoad();
  clearInterval(mindTimer);
  mindTimer = setInterval(() => { if (mindOpen) mindLoad(); }, 15000);
}
export function onCloseMemory() {
  mindOpen = false;
  clearInterval(mindTimer);
  mindTimer = null;
}
export function mindClose() {
  onCloseMemory();
  deps.closeSheet();
}
export function mindOpenDrawer() {
  deps.openMemory();
}
export function initMind() {
  $("membtn").onclick = () => mindOpenDrawer();
  $("mind-search-form").onsubmit = mindSearchSubmit;
  for (const t of MIND_TABS) {
    $("mind-tab-" + t).onclick = () => mindShow(t);
    $("mind-tab-" + t).addEventListener("keydown", ev => {
      if (ev.key !== "ArrowRight" && ev.key !== "ArrowLeft") return;
      ev.preventDefault();
      const i = MIND_TABS.indexOf(t);
      const next = MIND_TABS[(i + (ev.key === "ArrowRight" ? 1 : MIND_TABS.length - 1)) % MIND_TABS.length];
      mindShow(next);
      $("mind-tab-" + next).focus();
    });
  }
  for (const key of MIND_PROFILE) {
    const ta = $("mind-profile-" + key), save = $("mind-save-" + key), err = $("mind-err-" + key);
    ta.addEventListener("input", () => {
      mindDirty[key] = true;
      err.className = "mind-err";
      err.textContent = "";
      const limits = (mind && mind.profile && mind.profile.limits) || {};
      mindCount(key, limits[key]);
    });
    save.onclick = () => {
      save.disabled = true;
      err.className = "mind-err";
      err.textContent = "";
      api("mind/profile", {method: "PUT", body: {key, text: ta.value}})
        .then(() => {
          mindDirty[key] = false;
          save.disabled = false;
          err.className = "mind-err ok";
          err.textContent = tr("saved");
          mindLoad();
          mindSummary();
        })
        .catch(() => {
          save.disabled = false;
          err.className = "mind-err";
          err.textContent = tr("failed — try again");
        });
    };
  }
  on("sources", sourceProgress);
  on("mind", () => { mindSummary(); if (mindOpen) mindLoad(); });
}
