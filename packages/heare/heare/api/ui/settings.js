import { $, api, el, narrow, toast, tr } from "./core.js";

let modelListSeq = 0;

let deps = {
  getState: () => null,
  refresh: () => Promise.resolve(),
  featureLoad: () => Promise.resolve(),
  mindClose: () => {},
  previewHide: () => {},
  openSessions: () => {},
  openDetails: () => {},
  openChatMenu: () => {},
  closeChatMenu: () => {},
  newSession: () => {},
  isChatOpen: () => false,
  setSessionOpen: () => {},
  setAloud: () => {},
  getAloud: () => false,
  getVoice: () => null,
  drawLast: () => {},
  turn: () => Promise.resolve(),
};

export function configureSettings(next) {
  deps = {...deps, ...next};
}

export const anyOpen = () =>
  deps.isChatOpen() || ["system", "mind", "settings", "sheet"].some(id => $(id).classList.contains("on"));

export function systemClose() {
  const was = $("system").classList.contains("on");
  $("system").classList.remove("on");
  $("system").inert = true;
  $("system").setAttribute("aria-hidden", "true");
  document.body.classList.remove("sysopen");
  $("idbtn").setAttribute("aria-expanded", "false");
  if (!anyOpen()) $("veil").classList.remove("on");
  if (was) $("idbtn").focus();
}

export function systemOpen() {
  shut();
  $("system").classList.add("on");
  $("system").inert = false;
  $("system").setAttribute("aria-hidden", "false");
  document.body.classList.add("sysopen");
  $("idbtn").setAttribute("aria-expanded", "true");
  $("veil").classList.add("on");
  setTimeout(() => $("systemclose").focus(), 30);
}

export function openSheet(title, which = "screen") {
  deps.previewHide();
  if (narrow.matches && $("system").classList.contains("on")) systemClose();
  deps.mindClose();
  $("settings").classList.remove("on");
  $("settings").setAttribute("aria-hidden", "true");
  deps.setSessionOpen(which === "sessions");
  $("sheettitle").textContent = title;
  $("sessions-panel").hidden = which !== "sessions";
  $("stage").hidden = which === "sessions" || which === "parts";
  $("sheet").classList.toggle("wide", which === "details");
  $("sheet").classList.add("on");
  $("sheet").setAttribute("aria-hidden", "false");
  $("sheet").inert = false;
  $("veil").classList.add("on");
}

export function closeSheet() {
  deps.setSessionOpen(false);
  $("page-context").hidden = true;
  $("sheet").classList.remove("on");
  $("sheet").setAttribute("aria-hidden", "true");
  $("sheet").inert = true;
  if (!anyOpen()) $("veil").classList.remove("on");
}

export function rightShut() {
  deps.mindClose();
  closeSheet();
  $("settings").classList.remove("on");
  $("settings").setAttribute("aria-hidden", "true");
  if (!anyOpen()) $("veil").classList.remove("on");
}

export function shut() {
  deps.mindClose();
  closeSheet();
  systemClose();
  for (const id of ["veil", "settings"]) $(id).classList.remove("on");
  $("settings").setAttribute("aria-hidden", "true");
}

function voicePid() {
  const st = deps.getState();
  const part = Object.entries(st?.bodies || {}).find(([, b]) => b.channel === "voice" && b.state === "approved");
  return part ? part[0] : null;
}

export function drawTopbar() {
  const mic = $("mic"), sound = $("sound");
  const voice = deps.getVoice();
  if (mic) {
    const on = !!(voice && voice.mic);
    mic.classList.toggle("on", on);
    mic.setAttribute("aria-pressed", String(on));
  }
  if (sound) {
    const aloud = deps.getAloud();
    sound.classList.toggle("on", aloud);
    sound.setAttribute("aria-pressed", String(aloud));
  }
  deps.drawLast();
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

export function openSettings() {
  rightShut();
  fillProviders();
  $("modelcustom").value = "";
  $("tgnote").textContent = tr("Set TELEGRAM_BOT_TOKEN under Keys above.");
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
  keys();
  deps.featureLoad();
  $("settings").classList.add("on");
  $("settings").setAttribute("aria-hidden", "false");
  $("veil").classList.add("on");
}

export function initSettings() {
  $("veil").onclick = shut;
  document.addEventListener("keydown", e => { if (e.key === "Escape") shut(); });

  $("mic").onclick = () => {
    const pid = voicePid(), voice = deps.getVoice();
    if (!pid || !voice) { toast(tr("no microphone")); return; }
    deps.turn(pid, "mic", !voice.mic);
  };
  $("sound").onclick = () => deps.setAloud(!deps.getAloud());
  $("idbtn").onclick = () => { if ($("system").classList.contains("on")) systemClose(); else systemOpen(); };
  $("systemclose").onclick = () => systemClose();
  $("opensettings").onclick = () => openSettings();
  $("settingsclose").onclick = () => shut();
  $("sheetclose").onclick = closeSheet;
  $("detbtn").onclick = () => deps.openDetails();
  $("setbtn").onclick = openSettings;
  $("sessionsbtn").onclick = () => deps.openSessions();
  $("chatbtn").onclick = () => (deps.isChatOpen() ? deps.closeChatMenu() : deps.openChatMenu());
  $("chatnew").onclick = () => { deps.closeChatMenu(); deps.newSession(); };
  $("chatall").onclick = () => { deps.closeChatMenu(); deps.openSessions(); };
  document.addEventListener("pointerdown", ev => {
    if (deps.isChatOpen() && !ev.target.closest(".chatwrap")) deps.closeChatMenu();
  });
  document.addEventListener("keydown", ev => {
    if (deps.isChatOpen() && ev.key === "Escape") { ev.preventDefault(); deps.closeChatMenu(); }
  });
  $("system").inert = true;
  $("sheet").inert = true;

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
        deps.refresh().then(() => {
          if (!$("settings").classList.contains("on")) return;
          fillProviders();
          api("settings").then(s => loadModels(s[$("provider").value + "_model"] || ""))
            .catch(() => loadModels(""));
        }, () => {});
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
