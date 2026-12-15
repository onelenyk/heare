export const LOCALE = document.documentElement.lang === "uk" ? "uk-UA" : "en-US";
export const $ = id => document.getElementById(id);
export const narrow = matchMedia("(max-width:900px)");
export const DEMO = new URLSearchParams(location.search).get("demo") === "1";

const fill = (s, vars) => (vars ? s.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? vars[k] : m)) : s);
export const tr = (key, vars) => (typeof globalThis.tr === "function" ? globalThis.tr(key, vars) : fill(key, vars));
export const trn = (n, one, other, vars) => (typeof globalThis.trn === "function"
  ? globalThis.trn(n, one, other, vars)
  : fill(n === 1 ? one : other, {n, ...vars}));

export const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
};

export const escapeHtml = text =>
  String(text ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));

export function showPairing() {
  if (DEMO) return;
  const p = $("pairing");
  if (p) {
    p.hidden = false;
    setTimeout(() => $("paircode")?.focus(), 30);
  }
}

const webName = () => {
  const ua = navigator.userAgent;
  return /Edg\//.test(ua) ? "Edge" : /Chrome\//.test(ua) ? "Chrome"
    : /Firefox\//.test(ua) ? "Firefox" : /Safari\//.test(ua) ? "Safari" : tr("browser");
};

export function initPairing() {
  const form = $("pairform");
  if (form) {
    form.addEventListener("submit", async ev => {
      ev.preventDefault();
      const code = $("paircode").value.trim().toUpperCase();
      $("pairerror").textContent = "";
      try {
        const answer = await fetch("/api/pair", {
          method: "POST",
          credentials: "same-origin",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({code, kind: "window", name: webName()}),
        });
        if (answer.ok) { location.reload(); return; }
        $("pairerror").textContent = answer.status === 429
          ? tr("too many tries — wait a minute")
          : tr("the code is wrong or expired — take a new one: heare-brain code");
      } catch {
        $("pairerror").textContent = tr("the brain does not answer");
      }
    });
  }
  const reqBtn = $("code-request");
  if (reqBtn) {
    reqBtn.onclick = async () => {
      const button = $("code-request"), note = $("code-request-note");
      button.disabled = true;
      note.textContent = "";
      try {
        const answer = await fetch("/api/code-request", {
          method: "POST",
          credentials: "same-origin",
          headers: {"Content-Type": "application/json"},
        });
        note.textContent = answer.ok
          ? tr("the code is in Telegram — it lives five minutes")
          : answer.status === 429
            ? tr("a code was just sent — wait a minute")
            : tr("no Telegram chat is set up — use heare-brain code in the terminal");
      } catch {
        note.textContent = tr("the brain does not answer");
      } finally {
        button.disabled = false;
      }
    };
  }
}

export const api = (path, opts = {}) => fetch("/api/" + path, {
  ...opts,
  credentials: "same-origin",
  headers: {"Content-Type": "application/json"},
  body: opts.body ? JSON.stringify(opts.body) : undefined,
}).then(r => {
  if (r.status === 401) { showPairing(); return Promise.reject("pair"); }
  return r.ok ? r.json() : r.text().then(t => Promise.reject(t));
});

let toastTimer = 0;
export function toast(text) {
  const t = $("toast");
  if (!t) return;
  t.textContent = text;
  t.hidden = false;
  t.classList.remove("on");
  requestAnimationFrame(() => t.classList.add("on"));
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    t.classList.remove("on");
    setTimeout(() => { t.hidden = true; }, 200);
  }, 2400);
}

const listeners = new Map();
export function on(type, fn) {
  let set = listeners.get(type);
  if (!set) { set = new Set(); listeners.set(type, set); }
  set.add(fn);
  return () => { set.delete(fn); };
}

export function emit(type, data) {
  const set = listeners.get(type);
  if (!set) return;
  for (const fn of [...set]) {
    try { fn(data); } catch (err) { console.error("ui bus error:", type, err); }
  }
}

export function twice(button, asking, run) {
  const label = button.textContent;
  let armed = null;
  button.onclick = () => {
    if (armed) {
      clearTimeout(armed);
      armed = null;
      button.textContent = label;
      button.classList.remove("armed");
      run();
      return;
    }
    button.textContent = asking;
    button.classList.add("armed");
    armed = setTimeout(() => {
      armed = null;
      button.textContent = label;
      button.classList.remove("armed");
    }, 4000);
  };
}
