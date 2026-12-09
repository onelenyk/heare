import { $, LOCALE, api, el, toast, tr } from "./core.js";

const TARGETS = {
  me: {rgb: [95, 191, 143], amp: 1.0},
  it: {rgb: [157, 124, 255], amp: 1.05},
  idle: {rgb: [150, 144, 158], amp: 0.28},
};

const N_BARS = 28;
const barLevels = new Float32Array(N_BARS);
let curRgb = [150, 144, 158];
let curAmp = 0.28;
let who = "idle";
let rafId = 0;

let subWords = [];
let subOffsets = [];
let subIdx = -1;
let subLastTick = 0;
let subAutoAdvance = false;
let lastQuoteWho = "";
let lastQuoteText = "";

// Real-time browser microphone capture (SpeechRecognition or native macOS WKWebView bridge)
const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
const nativeHandler = () => window.webkit?.messageHandlers?.heareMic || null;
let rec = null;
let listening = false;
let liveLoop = false;
let listenMode = "dictate";
let dictateBefore = "";
let dictateAfter = "";
let restartTimer = 0;
let audioCtx = null;
let analyser = null;
let micStream = null;
let freqData = null;
let nativeLevel = 0;

let deps = {
  markAskedHere: () => {},
  onMicChange: () => {},
};

export function configureVoice(next) {
  deps = {...deps, ...next};
}

export function isBrowserListening() {
  return listening;
}

export function canBrowserListen() {
  return Boolean(Recognition || nativeHandler());
}

function stopAudioAnalyser() {
  analyser = null;
  freqData = null;
  if (micStream) {
    for (const track of micStream.getTracks()) track.stop();
    micStream = null;
  }
  if (audioCtx) {
    audioCtx.close().catch(() => {});
    audioCtx = null;
  }
}

async function startAudioAnalyser() {
  if (!navigator.mediaDevices?.getUserMedia) return;
  try {
    micStream = await navigator.mediaDevices.getUserMedia({audio: true});
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    audioCtx = new Ctx();
    const src = audioCtx.createMediaStreamSource(micStream);
    analyser = audioCtx.createAnalyser();
    analyser.fftSize = 64;
    analyser.smoothingTimeConstant = 0.72;
    src.connect(analyser);
    freqData = new Uint8Array(analyser.frequencyBinCount);
  } catch {
    stopAudioAnalyser();
  }
}

function clearRestartTimer() {
  if (restartTimer) {
    clearTimeout(restartTimer);
    restartTimer = 0;
  }
}

function finishListening() {
  listening = false;
  nativeLevel = 0;
  stopAudioAnalyser();
  if (who === "me") {
    who = "idle";
    updateHeaderState();
  }
  deps.onMicChange();
  if (liveLoop && who !== "it") {
    clearRestartTimer();
    restartTimer = setTimeout(() => {
      restartTimer = 0;
      if (liveLoop && !listening && who !== "it") {
        void startCapture("live");
      }
    }, 280);
  }
}

function applyDictateText(text, focus = false) {
  const clean = String(text || "").trim();
  const field = $("text");
  if (!field || !clean) return;
  const needLead = dictateBefore && !/\s$/.test(dictateBefore) ? " " : "";
  const needTrail = dictateAfter && !/^\s/.test(dictateAfter) ? " " : "";
  const inserted = `${needLead}${clean}${needTrail}`;
  field.value = `${dictateBefore}${inserted}${dictateAfter}`;
  const pos = dictateBefore.length + inserted.length;
  try { field.setSelectionRange(pos, pos); } catch {}
  if (focus) field.focus();
}

function showInterim(text) {
  const clean = String(text || "").trim();
  if (!clean) return;
  if (listenMode === "dictate") applyDictateText(clean, false);
  setVoiceHeard(clean);
}

function submitHeard(text) {
  const clean = String(text || "").trim();
  if (!clean) return;
  if (listenMode === "dictate") {
    applyDictateText(clean, true);
    return;
  }
  setVoiceHeard(clean);
  deps.markAskedHere();
  api("input", {method: "POST", body: {kind: "heard", channel: "screen", text: clean, addressed: true}})
    .catch(() => {});
}

window.__heareMicEvent = ev => {
  if (!ev || typeof ev !== "object") return;
  if (ev.type === "start") {
    listening = true;
    who = "me";
    updateHeaderState();
    deps.onMicChange();
  } else if (ev.type === "level") {
    nativeLevel = Number(ev.value) || 0;
  } else if (ev.type === "interim") {
    if (window.speechSynthesis) window.speechSynthesis.cancel();
    showInterim(ev.text);
  } else if (ev.type === "final") {
    submitHeard(ev.text);
  } else if (ev.type === "error") {
    liveLoop = false;
    clearRestartTimer();
    toast(ev.message || tr("no microphone"));
    finishListening();
  } else if (ev.type === "end") {
    finishListening();
  }
};

function startCapture(mode = "dictate") {
  listenMode = mode;
  if (mode === "dictate") {
    const field = $("text");
    if (field) {
      const s = typeof field.selectionStart === "number" ? field.selectionStart : field.value.length;
      const e = typeof field.selectionEnd === "number" ? field.selectionEnd : s;
      dictateBefore = field.value.slice(0, s);
      dictateAfter = field.value.slice(e);
    } else {
      dictateBefore = "";
      dictateAfter = "";
    }
  }
  clearRestartTimer();
  const bridge = nativeHandler();
  if (bridge) {
    if (window.speechSynthesis) window.speechSynthesis.cancel();
    if (listening) return true;
    bridge.postMessage({action: "start", lang: LOCALE});
    listening = true;
    who = "me";
    updateHeaderState();
    deps.onMicChange();
    return true;
  }
  if (!Recognition) {
    liveLoop = false;
    toast(tr("no microphone"));
    return false;
  }
  if (listening) return true;
  if (!rec) {
    rec = new Recognition();
    rec.lang = LOCALE;
    rec.interimResults = true;
    rec.continuous = false;
    rec.onstart = () => {
      void startAudioAnalyser();
    };
    rec.onresult = ev => {
      let interim = "";
      let final = "";
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const piece = ev.results[i][0].transcript;
        if (ev.results[i].isFinal) final += piece;
        else interim += piece;
      }
      if (interim.trim()) {
        if (window.speechSynthesis) window.speechSynthesis.cancel();
        showInterim(interim.trim());
      }
      if (final.trim()) submitHeard(final.trim());
    };
    rec.onerror = ev => {
      const err = ev?.error || "";
      if (err && err !== "aborted" && err !== "no-speech") {
        liveLoop = false;
        clearRestartTimer();
        toast(`${tr("no microphone")}: ${err}`);
      }
      finishListening();
    };
    rec.onend = () => {
      finishListening();
    };
  }
  if (window.speechSynthesis) window.speechSynthesis.cancel();
  try {
    rec.start();
    listening = true;
    who = "me";
    updateHeaderState();
    deps.onMicChange();
    return true;
  } catch (err) {
    liveLoop = false;
    toast(err?.message || tr("no microphone"));
    finishListening();
    return false;
  }
}

function stopCapture() {
  clearRestartTimer();
  const bridge = nativeHandler();
  if (bridge) {
    if (listening) bridge.postMessage({action: "stop"});
    return;
  }
  if (listening && rec) {
    try { rec.stop(); } catch {}
  }
}

export function startBrowserLive() {
  liveLoop = true;
  return startCapture("live");
}

export function stopBrowserLive() {
  liveLoop = false;
  stopCapture();
}

export function toggleBrowserMic(mode = "dictate") {
  if (listening) {
    stopCapture();
    return true;
  }
  return startCapture(mode);
}

function tokenize(text) {
  const words = [];
  const offsets = [];
  const re = /\S+/g;
  let m;
  while ((m = re.exec(text)) !== null) {
    words.push(m[0]);
    offsets.push(m.index);
  }
  return {words, offsets};
}

function renderSubtitles(activeIdx) {
  const box = $("voice-last");
  if (!box) return;
  box.replaceChildren();
  if (!subWords.length) {
    if (!lastQuoteText) {
      box.append(el("span", "vmuted", tr("Ready to listen or chat.")));
      return;
    }
    const prefix = lastQuoteWho === "me" ? tr("You") : tr("Last");
    box.append(el("b", "", prefix + ": "), `«${lastQuoteText}»`);
    return;
  }
  box.append(el("b", "", "heare: "));
  subWords.forEach((word, i) => {
    const cls = i < activeIdx ? "sub-word done" : i === activeIdx ? "sub-word now" : "sub-word";
    box.append(el("span", cls, word));
    if (i < subWords.length - 1) box.append(" ");
  });
}

function updateHeaderState() {
  const vbox = $("voice-box");
  const label = $("voice-label");
  const mode = $("voice-mode");
  const say = $("say");
  if (vbox) vbox.dataset.who = who;
  if (say) say.classList.toggle("listening", who === "me");
  if (mode) mode.textContent = who === "idle" ? "" : (who === "me" ? listenMode : "live");
  if (!label) return;
  label.replaceChildren();
  const dot = el("i", "vdot");
  const text = who === "me" ? tr("You are speaking")
    : who === "it" ? tr("heare is speaking")
    : tr("Quiet");
  label.append(dot, text);
}

function drawFrame(ts) {
  const canvas = $("voice-canvas");
  if (!canvas || !canvas.offsetParent) { rafId = 0; return; }
  const ctx = canvas.getContext("2d");
  if (!ctx) { rafId = 0; return; }

  const t = ts * 0.001;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = canvas.clientWidth || 226;
  const h = canvas.clientHeight || 44;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const tgt = TARGETS[who] || TARGETS.idle;
  for (let i = 0; i < 3; i++) curRgb[i] += (tgt.rgb[i] - curRgb[i]) * 0.1;
  curAmp += (tgt.amp - curAmp) * 0.1;
  const [r, g, b] = curRgb.map(Math.round);

  let liveLevel = 0;
  if (who === "me" && analyser && freqData) {
    analyser.getByteFrequencyData(freqData);
    let sum = 0;
    for (let i = 0; i < freqData.length; i++) sum += freqData[i];
    liveLevel = Math.min(1.4, (sum / (freqData.length * 255)) * 2.6);
  } else if (who === "me" && nativeLevel > 0) {
    liveLevel = Math.min(1.4, nativeLevel * 1.4);
  }

  const cadence = who === "idle"
    ? 0.25 + 0.1 * Math.sin(t * 1.4)
    : who === "me" && ((analyser && freqData) || nativeLevel > 0)
      ? 0.25 + liveLevel * 0.95
      : 0.45 + 0.55 * Math.max(0, Math.sin(t * (who === "me" ? 4.3 : 3.6)) * Math.cos(t * 1.7 + 0.8) + 0.55);

  if (who === "it" && subAutoAdvance && subWords.length && ts - subLastTick > 320) {
    subLastTick = ts;
    if (subIdx < subWords.length - 1) {
      subIdx += 1;
      renderSubtitles(subIdx);
    }
  }

  const mid = h / 2;
  const step = w / N_BARS;
  for (let i = 0; i < N_BARS; i++) {
    const distCenter = 1 - Math.abs((i / (N_BARS - 1)) * 2 - 1);
    let raw;
    if (who === "me" && analyser && freqData) {
      const bin = Math.min(freqData.length - 1, Math.floor((i / N_BARS) * (freqData.length * 0.75)));
      raw = Math.max(0.12, (freqData[bin] / 255) * 1.15) * (0.4 + 0.6 * distCenter);
    } else {
      raw = (0.35 + 0.65 * Math.abs(Math.sin(t * 7.2 + i * 0.65) * Math.cos(t * 3.1 - i * 0.4)))
        * (0.35 + 0.65 * distCenter) * curAmp * cadence;
    }
    barLevels[i] += (raw - barLevels[i]) * 0.32;
    const bh = Math.max(2, barLevels[i] * (h * 0.78));
    ctx.fillStyle = `rgba(${r},${g},${b},${0.16 + barLevels[i] * 0.24})`;
    ctx.fillRect(i * step + 1.5, mid - bh / 2, Math.max(2, step - 3), bh);
  }

  for (let layer = 0; layer < 2; layer++) {
    ctx.beginPath();
    const freq = layer === 0 ? 0.055 : 0.085;
    const speed = (who === "it" ? -1 : 1) * (layer === 0 ? 5.2 : 7.8);
    const scale = (layer === 0 ? 1 : 0.55) * curAmp * cadence * (h * 0.36);
    for (let x = 0; x <= w; x += 2) {
      const env = Math.sin((x / w) * Math.PI);
      const y = mid + (
        Math.sin(x * freq + t * speed) * 0.65
        + Math.sin(x * freq * 2.1 - t * speed * 1.3) * 0.35
      ) * scale * env;
      if (x === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.lineWidth = layer === 0 ? 2 : 1.1;
    ctx.strokeStyle = `rgba(${r},${g},${b},${layer === 0 ? 0.95 : 0.45})`;
    ctx.shadowColor = `rgba(${r},${g},${b},0.65)`;
    ctx.shadowBlur = layer === 0 ? 10 : 0;
    ctx.stroke();
    ctx.shadowBlur = 0;
  }

  rafId = requestAnimationFrame(drawFrame);
}

export function setVoicePhase(nextPhase) {
  if (listening && nextPhase === "idle") return;
  const nextWho = nextPhase === "hearing" ? "me"
    : nextPhase === "speaking" ? "it"
    : "idle";
  if (nextWho !== who) {
    who = nextWho;
    if (who !== "it" && subWords.length) {
      lastQuoteWho = "it";
      lastQuoteText = subWords.join(" ");
      subWords = [];
      subOffsets = [];
      subIdx = -1;
      subAutoAdvance = false;
      renderSubtitles(-1);
    }
    updateHeaderState();
  }
}

export function setVoiceHeard(text) {
  const clean = String(text || "").trim();
  if (!clean) return;
  subWords = [];
  subOffsets = [];
  subIdx = -1;
  subAutoAdvance = false;
  lastQuoteWho = "me";
  lastQuoteText = clean;
  renderSubtitles(-1);
}

export function startAgentSubtitles(text, autoAdvance = true) {
  const clean = String(text || "").trim();
  if (!clean) return;
  const {words, offsets} = tokenize(clean);
  subWords = words;
  subOffsets = offsets;
  subIdx = 0;
  subLastTick = performance.now();
  subAutoAdvance = autoAdvance;
  lastQuoteWho = "it";
  lastQuoteText = clean;
  who = "it";
  updateHeaderState();
  renderSubtitles(0);
}

export function syncAgentSubtitleChar(charIndex) {
  if (!subOffsets.length) return;
  let found = 0;
  for (let i = 0; i < subOffsets.length; i++) {
    if (subOffsets[i] <= charIndex) found = i;
    else break;
  }
  if (found !== subIdx) {
    subIdx = found;
    renderSubtitles(subIdx);
  }
}

export function finishAgentSubtitles() {
  if (subWords.length) {
    subAutoAdvance = false;
    renderSubtitles(subWords.length);
  }
  if (who === "it") {
    who = "idle";
    updateHeaderState();
  }
  if (liveLoop && !listening) {
    clearRestartTimer();
    restartTimer = setTimeout(() => {
      restartTimer = 0;
      if (liveLoop && !listening) void startCapture("live");
    }, 320);
  }
}

export function ensureVoiceCanvas() {
  if (!rafId && $("voice-canvas") && $("voice-canvas").offsetParent) {
    rafId = requestAnimationFrame(drawFrame);
  }
}

export function initVoice() {
  updateHeaderState();
  renderSubtitles(-1);
  ensureVoiceCanvas();
}
