import { $, api, el, tr } from "./core.js";

let modelListSeq = 0;
let liveMode = false;
let liveMicMuted = false;
let lastVoiceMic = null;
let lastNotifiedLive = false;
let preLiveAloud = null;
let settingsLoaded = false;
let modelsDirty = false;
let audioIn = localStorage.getItem("heare.audio.in") === "voice" ? "voice" : "web";
let audioOut = localStorage.getItem("heare.audio.out") === "voice" ? "voice" : "web";

let deps = {
  getState: () => null,
  refresh: () => Promise.resolve(),
  featureLoad: () => Promise.resolve(),
  onOpenMemory: () => {},
  onCloseMemory: () => {},
  previewHide: () => {},
  drawSessionRows: () => {},
  openDetails: () => {},
  newSession: () => {},
  setSessionOpen: () => {},
  setAloud: () => {},
  getAloud: () => false,
  getVoice: () => null,
  isBrowserListening: () => false,
  toggleBrowserMic: () => false,
  startBrowserLive: () => false,
  stopBrowserLive: () => {},
  drawLast: () => {},
  turn: () => Promise.resolve(),
  dockMeasure: () => {},
  onLiveChange: () => {},
};

export function usesVoiceOut() {
  return audioOut === "voice" && Boolean(voicePid());
}

export function isMicActive() {
  const voice = deps.getVoice();
  if (liveMode) {
    return !liveMicMuted && (useVoiceIn() ? Boolean(voice && voice.mic) : deps.isBrowserListening());
  }
  if (deps.isBrowserListening()) return true;
  return Boolean(voicePid() && voice && voice.mic);
}

export function configureSettings(next) {
  deps = {...deps, ...next};
}

const DIALOG_PANELS = {
  sys: "system",
  mem: "mind",
  ctx: "stage",
  general: "set-general",
  model: "set-model",
  keys: "set-keys",
  connect: "set-connect",
  sessions: "sessions-panel",
};

const DIALOG_TITLES = {
  sys: () => tr("System"),
  mem: () => tr("Memory"),
  ctx: () => tr("Details"),
  general: () => tr("General"),
  model: () => tr("Model"),
  keys: () => tr("Keys"),
  connect: () => tr("Connections"),
  sessions: () => tr("Chats"),
};

const SETTINGS_TABS = new Set(["general", "model", "keys", "connect"]);

export const anyOpen = () => $("sheet").classList.contains("on");

export function systemClose() { closeSheet(); }
export function systemOpen() { openDialog("sys"); }
export function rightShut() { closeSheet(); }

export function openDialog(tabKey = "sys", title = "") {
  deps.previewHide();
  const mapped = tabKey === "set" ? "general" : tabKey;
  const key = DIALOG_PANELS[mapped] ? mapped : "sys";
  deps.setSessionOpen(key === "sessions");
  if (key !== "mem") deps.onCloseMemory();

  $("sheettitle").textContent = title || DIALOG_TITLES[key]();
  for (const btn of document.querySelectorAll("#dialog-tabs .dtab")) {
    const active = btn.dataset.dtab === key;
    btn.classList.toggle("on", active);
    btn.setAttribute("aria-selected", String(active));
    btn.tabIndex = active ? 0 : -1;
    if (active) btn.scrollIntoView({inline: "nearest", block: "nearest"});
  }
  for (const [k, panelId] of Object.entries(DIALOG_PANELS)) {
    const node = $(panelId);
    if (node) node.hidden = k !== key;
  }
  $("page-context").hidden = key !== "ctx";
  $("sheet").classList.toggle("wide", key === "mem" || key === "ctx");
  $("sheet").classList.toggle("genwide", key === "general");

  if (SETTINGS_TABS.has(key)) {
    drawAudioRouting();
    if (!settingsLoaded || (key === "model" && modelsDirty)) {
      loadSettingsData();
      settingsLoaded = true;
      modelsDirty = false;
    } else if (key === "keys") {
      keys();
    }
  }
  if (key === "mem") deps.onOpenMemory();
  if (key === "sessions") deps.drawSessionRows();

  $("sheet").classList.add("on");
  $("sheet").setAttribute("aria-hidden", "false");
  $("sheet").inert = false;
  setTimeout(() => { if (!$("sheet").inert) $("sheetclose")?.focus(); }, 20);
  $("veil").classList.add("on");
}

export function openSheet(title, which = "screen") {
  const map = {sessions: "sessions", details: "ctx", system: "sys", memory: "mem", settings: "set"};
  openDialog(map[which] || "ctx", title);
}

export function closeSheet() {
  deps.setSessionOpen(false);
  deps.onCloseMemory();
  $("page-context").hidden = true;
  $("sheet").classList.remove("on");
  $("sheet").setAttribute("aria-hidden", "true");
  $("sheet").inert = true;
  $("veil").classList.remove("on");
}

export function shut() {
  closeSheet();
}

function voicePid() {
  const st = deps.getState();
  const part = Object.entries(st?.bodies || {}).find(([, b]) => b.channel === "voice" && b.state === "approved");
  return part ? part[0] : null;
}

function useVoiceIn() {
  return audioIn === "voice" && Boolean(voicePid());
}

function drawAudioRouting() {
  const inSel = $("audio-in"), outSel = $("audio-out"), note = $("audionote");
  if (inSel) inSel.value = audioIn;
  if (outSel) outSel.value = audioOut;
  if (note) {
    const pid = voicePid();
    note.textContent = pid
      ? tr("Voice part is connected.")
      : tr("Voice part is offline — Web page audio is used.");
  }
}

export function drawTopbar() {
  const voice = deps.getVoice();
  const curVoiceMic = voice ? Boolean(voice.mic) : null;
  if (useVoiceIn() && curVoiceMic !== null && curVoiceMic !== lastVoiceMic) {
    if (curVoiceMic && !liveMode) {
      liveMode = true;
      liveMicMuted = false;
    } else if (!curVoiceMic && liveMode && !liveMicMuted) {
      liveMode = false;
    }
  }
  lastVoiceMic = curVoiceMic;
  const micOn = liveMode
    ? !liveMicMuted && (useVoiceIn() ? Boolean(voice && voice.mic) : deps.isBrowserListening())
    : deps.isBrowserListening();
  const micMuted = liveMode && liveMicMuted;
  const aloud = usesVoiceOut() ? Boolean(voice && voice.speaker) : deps.getAloud();
  const liveBox = $("voice-box");
  if (liveBox) liveBox.hidden = !liveMode;
  const liveBtn = $("live-btn");
  if (liveBtn) {
    liveBtn.hidden = liveMode;
    liveBtn.classList.toggle("on", liveMode);
    liveBtn.setAttribute("aria-pressed", String(liveMode));
    liveBtn.title = liveMode ? tr("Stop LIVE") : tr("LIVE mode");
  }
  const liveMicBtn = $("live-mic");
  if (liveMicBtn) {
    liveMicBtn.classList.toggle("on", micOn);
    liveMicBtn.classList.toggle("muted", micMuted);
    liveMicBtn.setAttribute("aria-pressed", String(!micMuted));
    liveMicBtn.title = micMuted ? tr("Unmute microphone") : tr("Mute microphone");
  }
  const soundBtn = $("sound");
  if (soundBtn) {
    soundBtn.classList.toggle("on", aloud);
    soundBtn.classList.toggle("muted", !aloud);
    soundBtn.setAttribute("aria-pressed", String(aloud));
    soundBtn.title = aloud ? tr("Mute speaker") : tr("Unmute speaker");
  }
  const micBtn = $("mic");
  if (micBtn) {
    micBtn.hidden = liveMode;
    micBtn.classList.toggle("on", micOn);
    micBtn.classList.toggle("muted", micMuted);
    micBtn.setAttribute("aria-pressed", String(micOn));
    micBtn.title = tr("dictate");
  }
  drawAudioRouting();
  deps.drawLast();
  deps.dockMeasure();
  if (liveMode !== lastNotifiedLive) {
    lastNotifiedLive = liveMode;
    deps.onLiveChange(liveMode);
  }
  const chip = $("modelchip"), model = $("model");
  if (chip) chip.textContent = model && model.textContent ? model.textContent.split(" · ")[0] : "";
}

function keyRows(have) {
  const list = $("keylist");
  if (!have) {
    list.replaceChildren(el("p", "empty", tr("could not learn where the keys come from")));
    return;
  }
  list.replaceChildren(...Object.keys(have).map(name => {
    const info = have[name] || {};
    const state = info.env ? "env" : info.stored ? "stored" : "none";
    const row = el("div", "keyrow");
    row.append(el("span", "kname", name));
    const chip = el("span", "kchip " + state,
      {env: tr("in the environment"), stored: tr("saved"), none: tr("none")}[state]);
    row.append(chip);
    if (info.env) {
      const adopt = el("button", "kadopt", tr("Use the one from the environment"));
      adopt.type = "button";
      adopt.onclick = () => adoptKey(name, adopt, chip);
      row.append(adopt);
    }
    return row;
  }));
}

function adoptKey(name, button, chip) {
  button.disabled = true;
  api("keys/adopt", {method: "POST", body: {name}})
    .then(() => {
      chip.className = "kchip stored";
      chip.textContent = tr("saved");
      button.remove();
      $("keynote").textContent = tr("{name} is taken from the environment. It counts from the next reply.", {name});
      deps.refresh();
    })
    .catch(() => {
      $("keynote").textContent = tr("Could not take the key from the environment.");
      button.disabled = false;
    });
}

function keys() {
  api("keys").then(have => {
    const chosen = $("keyname").value;
    $("keyname").replaceChildren(...Object.keys(have).map(n => new Option(((have[n] || {}).source ? "✓ " : "— ") + n, n)));
    if (chosen) $("keyname").value = chosen;
    keyRows(have);
  }).catch(() => keyRows(null));
}

function loadModels(saved) {
  const pick = $("modelpick"), custom = $("modelcustom"), note = $("modelnote");
  const provider = $("provider").value;
  const seq = ++modelListSeq;
  custom.value = "";
  note.textContent = "";
  if (!provider) {
    pick.replaceChildren(new Option(tr("— default —"), ""));
    pick.disabled = false;
    return;
  }
  pick.disabled = true;
  pick.replaceChildren(new Option(tr("searching…"), ""));
  api("models?provider=" + encodeURIComponent(provider)).then(answer => {
    if (seq !== modelListSeq) return;
    const models = (answer && answer.models) || [];
    const frag = document.createDocumentFragment();
    frag.append(new Option(tr("— default —"), ""));
    for (const id of models) frag.append(new Option(id, id));
    pick.replaceChildren(frag);
    pick.disabled = false;
    const want = saved || "";
    if (want && models.includes(want)) pick.value = want;
    else { pick.value = ""; custom.value = want; }
  }).catch(() => {
    if (seq !== modelListSeq) return;
    pick.replaceChildren(new Option(tr("— default —"), ""));
    pick.disabled = false;
    custom.value = saved || "";
    note.textContent = tr("the list did not come — type the id.");
  });
}

function fillProviders() {
  const st = deps.getState();
  const m = (st && st.model) || {}, offers = m.providers || [];
  const chosen = $("provider").value;
  $("provider").replaceChildren(...offers.map(p => new Option(p, p)));
  $("provider").value = chosen && offers.includes(chosen) ? chosen : (m.wanted || m.provider || "");
}

function loadSettingsData() {
  fillProviders();
  $("modelcustom").value = "";
  api("settings").then(s => {
    loadModels(s[$("provider").value + "_model"] || "");
    $("tg-enabled").checked = s.telegram_enabled !== false;
    $("tg-allow").value = Array.isArray(s.telegram_allow_from)
      ? s.telegram_allow_from.join(",")
      : String(s.telegram_allow_from || "");
  }).catch(() => loadModels(""));
  $("provider").onchange = () => {
    api("settings")
      .then(s => loadModels(s[$("provider").value + "_model"] || ""))
      .catch(() => loadModels(""));
  };
  $("pair-code-box").hidden = true;
  $("pair-code-note").textContent = "";
  drawAudioRouting();
  keys();
  deps.featureLoad();
}

export function openSettings(tab = "general") {
  openDialog(tab);
}

export function initSettings() {
  $("veil").onclick = shut;
  $("sheetclose").onclick = closeSheet;
  $("sheet").inert = true;
  document.addEventListener("keydown", e => { if (e.key === "Escape") shut(); });

  for (const btn of document.querySelectorAll("#dialog-tabs .dtab")) {
    btn.onclick = () => {
      if (btn.dataset.dtab === "ctx") deps.openDetails();
      else openDialog(btn.dataset.dtab);
    };
  }
  const tabBar = $("dialog-tabs");
  if (tabBar) {
    tabBar.onkeydown = ev => {
      if (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight") return;
      const visible = [...tabBar.querySelectorAll(".dtab")].filter(b => b.offsetParent !== null);
      const idx = visible.indexOf(document.activeElement);
      if (idx < 0) return;
      ev.preventDefault();
      const next = visible[(idx + (ev.key === "ArrowRight" ? 1 : -1) + visible.length) % visible.length];
      next.focus();
      next.click();
    };
  }
  if ($("go-keys")) $("go-keys").onclick = () => openDialog("keys");

  const toggleLive = () => {
    const pid = voicePid();
    if (!liveMode) {
      let ok = true;
      if (useVoiceIn() && pid) {
        deps.stopBrowserLive();
        deps.turn(pid, "mic", true);
      } else {
        ok = deps.startBrowserLive();
      }
      if (!ok) {
        liveMode = false;
        drawTopbar();
        return;
      }
      liveMode = true;
      liveMicMuted = false;
      preLiveAloud = deps.getAloud();
      if (usesVoiceOut() && pid) {
        deps.turn(pid, "speaker", true);
      } else {
        deps.setAloud(true);
      }
    } else {
      liveMode = false;
      liveMicMuted = false;
      deps.stopBrowserLive();
      const voice = deps.getVoice();
      if (pid && (audioIn === "voice" || (voice && voice.mic))) deps.turn(pid, "mic", false);
      if (preLiveAloud !== null) {
        deps.setAloud(preLiveAloud);
        preLiveAloud = null;
      }
    }
    drawTopbar();
  };
  const toggleMic = () => {
    if (!liveMode) {
      deps.toggleBrowserMic("dictate");
      return;
    }
    liveMicMuted = !liveMicMuted;
    const pid = voicePid();
    if (useVoiceIn() && pid) {
      deps.turn(pid, "mic", !liveMicMuted);
    } else if (liveMicMuted) {
      deps.stopBrowserLive();
    } else {
      deps.startBrowserLive();
    }
    drawTopbar();
  };
  const toggleSound = () => {
    const pid = voicePid(), voice = deps.getVoice();
    if (usesVoiceOut() && pid) {
      deps.turn(pid, "speaker", !(voice && voice.speaker));
      return;
    }
    deps.setAloud(!deps.getAloud());
  };

  if ($("live-btn")) $("live-btn").onclick = toggleLive;
  if ($("live-hangup")) $("live-hangup").onclick = toggleLive;
  if ($("live-mic")) $("live-mic").onclick = toggleMic;
  $("mic").onclick = toggleMic;
  $("sound").onclick = toggleSound;
  if ($("audio-in")) $("audio-in").onchange = () => {
    audioIn = $("audio-in").value === "voice" ? "voice" : "web";
    localStorage.setItem("heare.audio.in", audioIn);
    if (liveMode && !liveMicMuted) {
      const pid = voicePid();
      if (useVoiceIn() && pid) {
        deps.stopBrowserLive();
        deps.turn(pid, "mic", true);
      } else {
        if (pid) deps.turn(pid, "mic", false);
        deps.startBrowserLive();
      }
    }
    drawTopbar();
  };
  if ($("audio-out")) $("audio-out").onchange = () => {
    audioOut = $("audio-out").value === "voice" ? "voice" : "web";
    localStorage.setItem("heare.audio.out", audioOut);
    if (liveMode) {
      const pid = voicePid();
      if (usesVoiceOut() && pid) {
        deps.setAloud(false);
        deps.turn(pid, "speaker", true);
      } else {
        deps.setAloud(true);
      }
    }
    drawTopbar();
  };

  $("idbtn").onclick = () => openDialog("sys");
  $("dock-sys").onclick = () => openDialog("sys");
  $("detbtn").onclick = () => deps.openDetails();
  $("setbtn").onclick = () => openSettings("general");
  for (const tab of document.querySelectorAll("[data-gentab]")) {
    tab.onclick = () => {
      const target = tab.dataset.gentab;
      for (const b of document.querySelectorAll("[data-gentab]")) {
        const on = b.dataset.gentab === target;
        b.classList.toggle("on", on);
        b.setAttribute("aria-selected", on ? "true" : "false");
      }
      for (const p of document.querySelectorAll("#set-general .gen-panel")) {
        p.hidden = p.id !== "gen-panel-" + target;
      }
    };
  }
  if ($("modelchip")) $("modelchip").onclick = () => openSettings("model");
  $("chatbtn").onclick = () => openDialog("sessions", tr("Chats"));

  $("save-tg").onclick = () => {
    const change = {
      telegram_enabled: $("tg-enabled").checked,
      telegram_allow_from: $("tg-allow").value.trim(),
    };
    api("settings", {method: "POST", body: change})
      .then(() => { $("tgnote").textContent = tr("Saved."); })
      .catch(why => { $("tgnote").textContent = tr("Not saved: {why}", {why}); });
  };
  $("save-model").onclick = () => {
    const provider = $("provider").value;
    const chosen = $("modelcustom").value.trim() || $("modelpick").value;
    const change = {llm_provider: provider, [provider + "_model"]: chosen};
    api("settings", {method: "POST", body: change})
      .then(() => { $("modelnote").textContent = tr("Saved. It counts from the next reply."); deps.refresh(); })
      .catch(why => { $("modelnote").textContent = tr("Not saved: {why}", {why}); });
  };
  $("save-key").onclick = () => {
    const name = $("keyname").value, value = $("keyvalue").value.trim();
    if (!value) return;
    $("keyvalue").value = "";
    api("keys", {method: "POST", body: {name, value}})
      .then(() => {
        $("keynote").textContent = tr("{name} is saved. It counts from the next reply.", {name});
        keys();
        modelsDirty = true;
        deps.refresh().then(() => { fillProviders(); }, () => {});
      })
      .catch(why => { $("keynote").textContent = tr("Not saved: {why}", {why}); });
  };

  $("lang").value = document.documentElement.lang;
  $("lang").onchange = () => api("settings", {method: "POST", body: {language: $("lang").value}})
    .then(() => location.reload());

  $("pair-code").onclick = () => {
    const button = $("pair-code"), note = $("pair-code-note");
    button.disabled = true;
    note.textContent = "";
    api("pair-code", {method: "POST"})
      .then(answer => {
        $("pair-code-value").textContent = answer.code;
        $("pair-code-copy").textContent = tr("Copy");
        $("pair-code-box").hidden = false;
      })
      .catch(why => {
        note.textContent = why === "too fast"
          ? tr("wait a couple of seconds and try again")
          : tr("could not get a code");
      })
      .finally(() => { button.disabled = false; });
  };
  $("pair-code-copy").onclick = () => {
    const code = $("pair-code-value").textContent;
    if (!code) return;
    navigator.clipboard.writeText(code).then(() => {
      $("pair-code-copy").textContent = tr("Copied");
      setTimeout(() => { $("pair-code-copy").textContent = tr("Copy"); }, 1500);
    }).catch(() => {});
  };
}
