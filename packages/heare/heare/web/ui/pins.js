import { $, DEMO, api, el, escapeHtml, on, toast, tr } from "./core.js";
import { DEMO_FEED, DEMO_PINS, drawCube, registerCubeGame, unregisterCubeGame } from "./demo.js";
import { loadSessions } from "./sessions.js";

let deps = {
  getSession: () => "",
  renderContent: () => el("div"),
  msgEl: () => el("div"),
  feedToEnd: () => {},
};

export let pinState = {trail: [], shelf: [], all: []};

export function configurePins(next) {
  deps = {...deps, ...next};
}

export function setPinState(next) {
  pinState = next;
}

export function getPinState() {
  return pinState;
}

export function isPinned(mid) {
  if (!mid) return false;
  const list = pinState.all && pinState.all.length
    ? pinState.all
    : [...(pinState.trail || []), ...(pinState.shelf || [])];
  return list.some(p => (p.message || p.mid) === mid);
}

const THUMB = {text: "¶", html: "▤", table: "▤", weather: "☀", image: "▣",
  audio: "♫", video: "▶", link: "↗", ask: "?", step: "·", game: "◉", pin: "⌖"};
let previewTimer = 0;
let previewCube = null;
export function dockMeasure() {
  const chat = $("chat"), dock = $("pin-dock"), composer = $("composer");
  if (!chat || !dock || !composer) return;
  chat.style.setProperty("--dock-h", dock.offsetHeight + "px");
  chat.style.setProperty("--comp-h", composer.offsetHeight + "px");
}
export const PIN_TICO = {
  weather: `<svg class="tico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M19.1 4.9l-1.4 1.4M6.3 17.7l-1.4 1.4"/></svg>`,
  table: `<svg class="tico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18M9 9v11M15 9v11"/></svg>`,
  audio: `<svg class="tico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4 10v4M8 7v10M12 4v16M16 8v8M20 11v2"/></svg>`,
  video: `<svg class="tico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="5" width="14" height="14" rx="2"/><path d="M17 10l4-2v8l-4-2"/></svg>`,
  image: `<svg class="tico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="M21 16l-5-5-6 6"/></svg>`,
  link: `<svg class="tico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18"/></svg>`,
  game: `<svg class="tico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"><path d="M12 3 21 8v8l-9 5-9-5V8Z"/><path d="M3 8l9 5 9-5M12 13v8"/></svg>`,
  text: `<svg class="tico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M5 6h14M5 10h14M5 14h9M5 18h6"/></svg>`,
};
PIN_TICO.web = PIN_TICO.link;
PIN_TICO.code = PIN_TICO.text;
function pinImage(p) {
  if (p.kind !== "image" && !(p.artifact && /^image\//.test(String(p.artifact.mime || "")))) return "";
  if (p.src) return p.src;
  const mid = p.message || p.mid;
  const node = mid ? $("flow").querySelector(`[data-mid="${mid}"]`) : null;
  const img = node && node.querySelector(".ph img, img.msg-media");
  if (img) return img.src;
  const a = p.artifact || {};
  return a.file && p.session
    ? `/api/sessions/${encodeURIComponent(p.session)}/files/${encodeURIComponent(a.file)}`
    : "";
}
function pinChip(p) {
  const mid = p.message || p.mid;
  const chip = el("button", "pinchip" + (p.shelf ? " shelf" : "") + (p.missing ? " missing" : ""));
  chip.type = "button"; chip.dataset.mid = mid;
  const thumb = el("span", "pinchip-thumb");
  const picture = pinImage(p);
  if (picture) {
    const img = el("img"); img.src = picture; img.alt = ""; img.loading = "lazy";
    thumb.append(img);
  } else if (p.thumbHtml) thumb.innerHTML = p.thumbHtml;
  else thumb.innerHTML = PIN_TICO[p.kind] || PIN_TICO[p.kind === "html" ? "table" : "text"];
  const text = el("span", "pinchip-text");
  text.append(el("b", "", p.missing ? tr("Message unavailable") : p.title),
              el("small", "", p.line || ""));
  const x = el("span", "pinchip-x", "×");
  x.setAttribute("role", "button"); x.setAttribute("tabindex", "0");
  x.setAttribute("aria-label", tr("Unpin"));
  x.onclick = async e => { e.stopPropagation(); previewHide(); await togglePin(mid); };
  chip.append(thumb, text, x);
  chip.onclick = () => { previewHide(); goToPin(p); };
  chip.onmouseenter = () => { if (window.matchMedia("(hover: hover)").matches) previewShow(p, chip); };
  chip.onmouseleave = previewHide;
  chip.onfocus = () => previewShow(p, chip);
  chip.onblur = previewHide;
  return chip;
}
function messageFor(p) {
  const mid = p.message || p.mid;
  const node = mid ? $("flow").querySelector(`[data-mid="${mid}"]`) : null;
  if (node) { const body = node.querySelector(".content"); return body ? {html: body.innerHTML} : null; }
  const demo = DEMO_FEED.find(x => x.id === mid);
  return demo && demo.html ? demo : null;
}
async function goToPin(p) {
  const mid = p.message || p.mid;
  if (p.session && p.session !== deps.getSession()) {
    try {
      await api(`sessions/${p.session}/open`, {method: "POST"});
      await loadSessions();
      loadPins();
      requestAnimationFrame(() => {
        const m = $("flow").querySelector(`[data-mid="${mid}"]`);
        if (m) m.scrollIntoView({behavior: "smooth", block: "center"});
      });
    } catch { toast(tr("Wait for the reply to end.")); }
    return;
  }
  const m = $("flow").querySelector(`[data-mid="${mid}"]`);
  if (m) { m.scrollIntoView({behavior: "smooth", block: "center"}); m.classList.add("flash"); setTimeout(() => m.classList.remove("flash"), 1200); }
  else toast(tr("another conversation"));
}
export async function togglePin(mid) {
  if (DEMO) {
    const all = [...(pinState.trail || []), ...(pinState.shelf || [])];
    const found = all.find(p => (p.message || p.mid) === mid);
    if (found) {
      pinState.trail = (pinState.trail || []).filter(p => p !== found);
      pinState.shelf = (pinState.shelf || []).filter(p => p !== found);
      toast(tr("unpinned"));
    } else {
      const m = DEMO_FEED.find(x => x.id === mid) || {};
      const kind = m.kind === "html" ? (m.artifact || {}).label || "html" : (m.kind || "text");
      const title = m.title || (m.artifact || {}).title || String(m.text || "").slice(0, 46) || tr("Message");
      pinState.trail = [...(pinState.trail || []), {mid, kind, title, line: m.time || ""}];
      toast(tr("pinned"));
    }
    const node = $("flow").querySelector(`[data-mid="${mid}"]`);
    if (node) {
      const on = !found;
      node.classList.toggle("pinned", on);
      const b = node.querySelector(".pinbtn");
      if (b) { b.classList.toggle("on", on); b.title = on ? tr("Unpin") : tr("Pin"); }
    }
    dockRender();
    return;
  }
  const found = (pinState.all || []).find(p => (p.message || p.mid) === mid);
  try {
    const action = found
      ? {name: "unpin", value: found.id}
      : {name: "add", value: mid};
    await api("features/pins/act", {method: "POST", body: action});
    toast(tr(found ? "unpinned" : "pinned"));
  } catch { toast(tr("could not pin")); return; }
  const node = $("flow").querySelector(`[data-mid="${mid}"]`);
  if (node) {
    node.classList.toggle("pinned", !found);
    const b = node.querySelector(".pinbtn");
    if (b) b.classList.toggle("on", !found);
  }
  await loadPins();
}
function passedDock(mid) {
  const feed = $("feed");
  const node = mid ? $("flow").querySelector(`[data-mid="${mid}"]`) : null;
  if (!node || !feed) return false;
  return node.getBoundingClientRect().bottom <= feed.getBoundingClientRect().top + 8;
}
function arrangePins() {
  if (DEMO) return;
  const all = pinState.all || [];
  pinState.trail = all.filter(p => p.session === deps.getSession() && !p.missing && passedDock(p.message));
  pinState.shelf = all.filter(p => p.session !== deps.getSession() || p.missing);
  dockRender();
}
export async function loadPins() {
  if (DEMO) { pinState = DEMO_PINS; dockRender(); return; }
  try {
    const got = await api("features");
    const panel = (got.features || []).find(f => f.id === "pins");
    pinState = {trail: [], shelf: [], all: (panel && panel.items) || []};
    arrangePins();
  } catch { }
}
const KIND_LABEL = {
  weather: () => tr("Weather"), table: () => tr("Table"), game: () => tr("3D"),
  image: () => tr("Photo"), audio: () => tr("Audio"), video: () => tr("Video"),
  link: () => tr("Link"), web: () => tr("Web"), code: () => tr("Code"),
  html: () => tr("Card"), card: () => tr("Card"),
};
const kindLabel = kind => (KIND_LABEL[kind] ? KIND_LABEL[kind]() : tr("Message"));
export function previewShow(p, chip) {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(() => {
    const pv = $("pinpreview");
    const m = messageFor(p);
    const head = el("div", "pv-head");
    head.append(el("span", "", kindLabel(p.kind) || tr("Pinned")),
                el("b", "", p.missing ? tr("Message unavailable") : p.title));
    const body = el("div", "pv-body");
    const picture = !m && pinImage(p);
    body.innerHTML = m ? m.html
      : picture
        ? `<figure class="artifact photo"><div class="ph"><img src="${escapeHtml(picture)}" alt=""></div>` +
          `${p.line ? `<figcaption class="cap">${escapeHtml(p.line)}</figcaption>` : ""}</figure>`
        : `<p>${tr("This message is not loaded.")}</p>`;
    const hint = el("div", "pv-hint", tr("Go to the message"));
    pv.replaceChildren(head, body, hint); pv.hidden = false;
    const card = body.querySelector(".game");
    if (card) {
      card.querySelector(".gameover")?.remove();
      const canvas = card.querySelector("canvas");
      if (canvas) {
        previewCube = {card, canvas, ctx: canvas.getContext("2d"), playing: true, angle: .7};
        registerCubeGame(previewCube);
        requestAnimationFrame(() => drawCube(previewCube));
      }
    }
    hint.onclick = () => { previewHide(); goToPin(p); };
    const r = chip.getBoundingClientRect(), w = pv.offsetWidth, h = pv.offsetHeight;
    pv.style.left = Math.max(12, Math.min(r.left, innerWidth - w - 12)) + "px";
    pv.style.top = Math.max(12, Math.min(r.bottom + 8, innerHeight - h - 12)) + "px";
  }, 120);
}
export function previewHide() {
  clearTimeout(previewTimer);
  if (previewCube) {
    unregisterCubeGame(previewCube);
    previewCube = null;
  }
  $("pinpreview").hidden = true;
}
export function applyPins() {
  $("flow").querySelectorAll(".msg").forEach(node => {
    node.classList.toggle("pinned", isPinned(node.dataset.mid));
  });
}
export function dockRender() {
  const dock = $("pin-dock");
  if (!dock) return;
  applyPins();
  const pins = [...pinState.trail, ...pinState.shelf];
  dock.replaceChildren(...pins.map(pinChip));
  dockMeasure();
}
let dockFrame = 0;
export function initPins() {
  dockRender();
  $("feed")?.addEventListener("scroll", () => {
    previewHide();
    if (DEMO || dockFrame) return;
    dockFrame = requestAnimationFrame(() => { dockFrame = 0; arrangePins(); });
  }, {passive: true});
  $("pin-dock")?.addEventListener("scroll", previewHide, {passive: true});
  document.addEventListener("pointerdown", ev => {
    if (!ev.target.closest("#pinpreview") && !ev.target.closest(".pinchip")) previewHide();
  });
  document.addEventListener("keydown", ev => { if (ev.key === "Escape") previewHide(); });
  on("feature", () => { loadPins(); });
  on("sessions", () => { loadPins(); });
}
