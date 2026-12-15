import { $, api, el, on, tr, trn } from "./core.js";
import { controlsFor } from "./controls.js";

let featureGroups = [];
let featureList = [];
const FEATURE_STATE = {
  running: tr("working"),
  off: tr("off"),
  error: tr("failure"),
  ready: tr("done"),
};

const customModules = new Map();
const mountedHosts = new Map();  // feature.id -> { host, mod, url }
const loadedCss = new Set();

function ensureFeatureCss(href, id) {
  if (!href || loadedCss.has(href)) return;
  loadedCss.add(href);
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = href;
  link.dataset.featureCss = id;
  document.head.append(link);
}

async function mountCustomFeature(f, host) {
  const ctx = {
    feature: f,
    act: (name, value) => featureTurn(f.id, name, value),
    api,
    tr,
    trn,
    el,
    on,
    controlsFor,
  };
  try {
    let mod = customModules.get(f.ui);
    if (!mod) {
      mod = await import(f.ui);
      customModules.set(f.ui, mod);
    }
    const prev = mountedHosts.get(f.id);
    if (prev && prev.host === host && prev.url === f.ui && typeof mod.update === "function") {
      mod.update(host, f, ctx);
      return;
    }
    if (prev && typeof prev.mod?.unmount === "function") {
      try { prev.mod.unmount(prev.host); } catch (err) { console.error("feature unmount:", f.id, err); }
    }
    host.replaceChildren();
    if (typeof mod.mount === "function") {
      mod.mount(host, ctx);
    }
    mountedHosts.set(f.id, {host, mod, url: f.ui});
  } catch (err) {
    console.error("feature ui error:", f.id, err);
    host.replaceChildren(el("p", "feat-note featurefail", tr("could not read it")));
  }
}

function featureCard(f) {
  const card = el("article", "feature"), top = el("div", "feat-top");
  top.append(el("b", "feat-name", tr(f.title || f.id)));
  const state = f.state || "off", stateText = FEATURE_STATE[state] || state;
  if (state !== "ready") top.append(el("span", "fstate " + state, stateText));
  card.append(top);
  if (f.about) card.append(el("p", "feat-about", tr(f.about)));
  if (f.note && f.note !== stateText) card.append(el("p", "feat-note", f.note));

  if (f.css) ensureFeatureCss(f.css, f.id);
  if (f.ui) {
    const prev = mountedHosts.get(f.id);
    const host = prev && prev.url === f.ui ? prev.host : el("div", "feat-custom");
    host.dataset.featureId = f.id;
    card.append(host);
    void mountCustomFeature(f, host);
    return card;
  }

  // The note already states the last run; a label would say it twice.
  const visible = (f.controls || []).filter(c => c.kind !== "label" || !f.note
    || !String(f.note).includes(String(c.value ?? "")));
  const controls = controlsFor(
    "feature:" + f.id,
    {state: "approved", ui: visible, values: {}},
    "",
    (name, value) => featureTurn(f.id, name, value),
  );
  if (controls) card.append(controls);
  return card;
}

export function featureDraw() {
  const box = $("features");
  const slotIds = ["role_models", "jobs", "runs", "logs"];
  for (const id of slotIds) {
    const slot = $("feat-slot-" + id);
    if (slot) slot.replaceChildren();
  }
  if (!featureList.length) {
    for (const [id, entry] of mountedHosts) {
      if (typeof entry.mod?.unmount === "function") {
        try { entry.mod.unmount(entry.host); } catch {}
      }
      mountedHosts.delete(id);
    }
    if (box) {
      box.replaceChildren();
      box.hidden = true;
    }
    return;
  }
  const activeIds = new Set(featureList.map(f => f.id));
  for (const [id, entry] of mountedHosts) {
    if (!activeIds.has(id)) {
      if (typeof entry.mod?.unmount === "function") {
        try { entry.mod.unmount(entry.host); } catch {}
      }
      mountedHosts.delete(id);
    }
  }
  const slotted = new Set();
  for (const f of featureList) {
    const slot = $("feat-slot-" + f.id);
    if (slot) {
      slot.append(featureCard(f));
      slotted.add(f.id);
    }
  }
  if (!box) return;
  const remaining = featureList.filter(f => !slotted.has(f.id));
  if (!remaining.length) {
    box.replaceChildren();
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const frag = document.createDocumentFragment();
  const seen = new Set();
  const groups = [...featureGroups].sort((a, b) => (a.order ?? 0) - (b.order ?? 0));
  for (const g of groups) {
    const items = remaining
      .filter(f => f.group === g.id)
      .sort((a, b) => (a.order ?? 0) - (b.order ?? 0));
    if (!items.length) continue;
    seen.add(g.id);
    frag.append(el("h3", "", tr(g.title || g.id)));
    for (const f of items) frag.append(featureCard(f));
  }
  const rest = remaining
    .filter(f => !seen.has(f.group))
    .sort((a, b) => (a.order ?? 0) - (b.order ?? 0));
  if (rest.length) {
    frag.append(el("h3", "", tr("Other")));
    for (const f of rest) frag.append(featureCard(f));
  }
  box.replaceChildren(frag);
}

export function featureLoad() {
  return api("features").then(answer => {
    featureGroups = Array.isArray(answer && answer.groups) ? answer.groups : [];
    featureList = Array.isArray(answer && answer.features) ? answer.features : [];
    featureDraw();
  }).catch(() => {
    featureGroups = [];
    featureList = [];
    const box = $("features");
    if (!box) return;
    box.hidden = false;
    box.replaceChildren(el("p", "note featurefail", tr("could not read it")));
  });
}

export function featureTurn(id, name, value) {
  return api(`features/${encodeURIComponent(id)}/act`, {method: "POST", body: {name, value}})
    .then(answer => {
      if (!answer || !answer.ok || !answer.feature) { featureLoad(); return; }
      const at = featureList.findIndex(f => f.id === id);
      if (at < 0) { featureLoad(); return; }
      featureList[at] = answer.feature;
      featureDraw();
    })
    .catch(() => { featureLoad(); });
}

export function initFeatures() {
  on("feature", () => { featureLoad(); });
}
