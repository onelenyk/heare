import { $, toast, tr } from "./core.js";
import { dockMeasure } from "./pins.js";

export function initMedia() {}

const mmss = sec => {
  if (!isFinite(sec)) return "—";
  const m = Math.floor(sec / 60), s = Math.round(sec % 60);
  return m + ":" + String(s).padStart(2, "0");
};
function mediaBox(node) { return node.closest(".aud, .vid"); }
document.addEventListener("loadedmetadata", ev => {
  const el = ev.target;
  if (!el || !el.tagName || !/^(AUDIO|VIDEO)$/.test(el.tagName)) return;
  const box = mediaBox(el), out = box && box.querySelector("[data-dur]");
  if (out) out.textContent = mmss(el.duration);
}, true);
for (const type of ["play", "pause", "ended"]) {
  document.addEventListener(type, ev => {
    const el = ev.target;
    if (!el || !el.tagName || !/^(AUDIO|VIDEO)$/.test(el.tagName)) return;
    const box = mediaBox(el);
    if (!box) return;
    box.classList.toggle("playing", type === "play" && !el.paused);
    const btn = box.querySelector("[data-audio], [data-video]");
    if (btn) btn.textContent = (type === "play" && !el.paused) ? "❚❚" : "▶";
  }, true);
}
export function liveFullClose() {
  $("livefull").hidden = true;
  const liveFrame = $("livefull-frame");
  liveFrame.removeAttribute("src");
  liveFrame.removeAttribute("srcdoc");
  liveFrame.setAttribute("sandbox", "allow-scripts");
  document.body.classList.remove("livefull-open");
}
$("livefull-close").onclick = liveFullClose;
document.addEventListener("keydown", ev => {
  if (ev.key === "Escape" && !$("livefull").hidden) liveFullClose();
});
$("flow").addEventListener("click", ev => {
  const wide = ev.target.closest("[data-wide]");
  if (wide) {
    const msg = wide.closest(".msg");
    const on = msg.classList.toggle("wide");
    wide.title = on ? tr("narrow") : tr("full width");
    dockMeasure();
    return;
  }
  const reload = ev.target.closest("[data-web-reload]");
  if (reload) {
    const frame = reload.closest(".artifact")?.querySelector(".webframe");
    if (frame) frame.src = frame.src;
    return;
  }
  const full = ev.target.closest("[data-live-full]");
  if (full) {
    const card = full.closest(".artifact"), frame = card && card.querySelector(".liveframe");
    if (frame) {
      const title = card.querySelector(".art-head b");
      $("livefull-title").textContent = title ? title.textContent : "";
      const liveFrame = $("livefull-frame");
      if (frame.hasAttribute("src")) {
        liveFrame.setAttribute("sandbox", frame.getAttribute("sandbox") || "allow-scripts allow-same-origin allow-forms allow-popups");
        liveFrame.removeAttribute("srcdoc");
        liveFrame.src = frame.getAttribute("src") || frame.src;
      } else {
        liveFrame.setAttribute("sandbox", "allow-scripts");
        liveFrame.removeAttribute("src");
        liveFrame.srcdoc = frame.srcdoc;
      }
      $("livefull").hidden = false;
      document.body.classList.add("livefull-open");
    }
    return;
  }
  const aud = ev.target.closest("[data-audio]");
  if (aud) {
    const media = aud.closest(".aud").querySelector("audio");
    if (!media) return;
    if (media.paused) media.play().catch(() => {}); else media.pause();
    return;
  }
  const vid = ev.target.closest("[data-video]");
  if (vid) {
    const media = vid.closest(".vid").querySelector("video");
    if (!media) return;
    if (media.paused) media.play().catch(() => {}); else media.pause();
    return;
  }
  const ask = ev.target.closest("[data-ask]");
  if (ask) {
    const box = ask.closest(".ask");
    const yes = ask.dataset.ask === "yes";
    box.querySelector(".acts").outerHTML = `<div class="askdone">${yes ? "✓ " + tr("Allowed") : "✕ " + tr("Not now")}</div>`;
    toast(tr("This is a mock"));
  }
});

