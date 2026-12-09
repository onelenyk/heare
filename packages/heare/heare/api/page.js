import { DEMO, $, emit, initPairing, toast, tr } from "./ui/core.js";
import { setControlSender } from "./ui/controls.js";
import { featureLoad, initFeatures } from "./ui/features.js";
import {
  closeChatMenu, configureSessions, drawChatRows, drawSessionRows,
  getSession, initSessions, isChatOpen, loadSessions, newSession,
  openChatMenu, openSessions, setChatTitle, setSession, setSessionList,
  setSessionOpen,
} from "./ui/sessions.js";
import {
  PART_LABEL, PART_PLACE, PART_STATE, configureParts, initParts, openPart,
  partCall, partRow, parts, typingIn,
} from "./ui/parts.js";
import {
  configureMachines, drawFleet, getMachineList, initMachines, loadMachines,
  setMachineList, setUpdateState,
} from "./ui/machines.js";
import {
  closeSheet, configureSettings, drawTopbar, initSettings, openDialog,
  openSettings, openSheet, rightShut, shut, usesVoiceOut, isMicActive,
} from "./ui/settings.js";
import {
  configureMind, initMind, mindClose, mindOpenDrawer, mindShow, mindSummary,
  onCloseMemory, onOpenMemory,
} from "./ui/mind.js";
import {
  PIN_TICO, configurePins, dockMeasure, dockRender, initPins, isPinned,
  loadPins, previewHide, setPinState,
} from "./ui/pins.js";
import {
  NOW, WHY, appendThinking, aside, chipped, clearPending, clock, configureChat,
  drawLast, feedAppend, feedClear, feedEmpty, feedToEnd, finishTrace, getPending,
  line, msgEl, noteActivity, onMessage, renderContent, setWriting, step, turnMsg,
  writing,
} from "./ui/chat.js";
import { configureContext, drawContext, openDetails } from "./ui/context.js";
import {
  ask, askedAt, askedHere, configurePanel, drawUpdate, getAloud, getState,
  getVoice, getWebPid, knock, noteTask, phase, refresh, setAloud, setStateVars,
  show, spark, speak, speeds, turn,
} from "./ui/panel.js";
import {
  configureVoice, ensureVoiceCanvas, finishAgentSubtitles, initVoice, isBrowserListening,
  setVoiceHeard, setVoicePhase, startAgentSubtitles, startBrowserLive,
  stopBrowserLive, syncAgentSubtitleChar, toggleBrowserMic,
} from "./ui/voice.js";

initPairing();
setControlSender(turn);

configureChat({
  getSession,
  isPinned,
  dockRender,
  loadPins,
  previewHide,
  PIN_TICO,
  turn,
});
configurePins({
  getSession,
  renderContent,
  msgEl,
  feedToEnd,
});
configureContext({
  getState,
  getMachineList,
  openSheet,
});
configurePanel({
  NOW,
  getPending,
  clearPending,
  noteActivity,
  clock,
  drawTopbar,
  drawLast,
  parts,
  mindSummary,
  drawContext,
  dockMeasure,
  setUpdateState,
  openSheet,
  closeSheet,
  line,
  aside,
  feedToEnd,
  setVoicePhase,
  startAgentSubtitles,
  syncAgentSubtitleChar,
  finishAgentSubtitles,
  usesVoiceOut,
  isMicActive,
});
configureSessions({
  openSheet,
  closeSheet,
  aside,
  feedClear,
  feedEmpty,
  feedAppend,
  feedToEnd,
  turnMsg,
  chipped,
  clearPending,
  demoSession: async id => {
    const { demoSession } = await import("./ui/demo.js");
    demoSession(id, {setSession, feedClear, feedAppend, msgEl, feedToEnd});
  },
});
configureParts({
  getState,
  getWebPid,
  getMachineList,
  drawFleet,
  turn,
});
configureMachines({
  getState,
  parts,
  partRow,
  partCall,
  typingIn,
  openPart,
  PART_LABEL,
  PART_PLACE,
  PART_STATE,
});
configureSettings({
  getState,
  refresh,
  featureLoad,
  onOpenMemory,
  onCloseMemory,
  previewHide,
  drawSessionRows,
  openDetails,
  newSession,
  setSessionOpen,
  setAloud,
  getAloud,
  getVoice,
  isBrowserListening,
  toggleBrowserMic,
  startBrowserLive,
  stopBrowserLive,
  drawLast,
  turn,
  dockMeasure,
  onLiveChange: (on) => {
    if (on) {
      ensureVoiceCanvas();
      feedToEnd();
    }
  },
});
configureVoice({
  markAskedHere: () => setStateVars({askedHere: true}),
  onMicChange: drawTopbar,
});
configureMind({
  openMemory: () => openDialog("mem", tr("Memory")),
  closeSheet,
});

initFeatures();
initSessions();
initParts();
initMachines();
initSettings();
initMind();
initPins();
initVoice();

let restoring = null;
try { restoring = sessionStorage.getItem("heare-restoring"); sessionStorage.removeItem("heare-restoring"); } catch (_) {}
if (restoring) { mindOpenDrawer(); mindShow("backups"); }

if (!DEMO) {
  const stream = new EventSource("/api/events");
  stream.onmessage = m => {
    const e = JSON.parse(m.data);
    if (e.kind === "sessions") { loadSessions().catch(() => {}); loadPins(); }
    else if (e.kind === "message") {
      onMessage(e);
      if (e.op === "add" && e.message && e.message.who === "me" && e.message.text) {
        setVoiceHeard(e.message.text);
      }
    }
    else if (e.kind === "pin") loadPins();
    else if (e.kind === "heard") {
      finishTrace();
      setWriting(null);
      setStateVars({askedAt: e.at});
      if (e.text) setVoiceHeard(e.text);
    }
    else if (e.kind === "thinking") appendThinking(e.text);
    else if (e.kind === "reply") {
      const cur = writing || line("", "it");
      if (!writing) setWriting(cur);
      cur.firstChild ? cur.firstChild.textContent += e.text : cur.append(e.text);
      feedToEnd();
    }
    else if (e.kind === "said") {
      finishTrace();
      if (writing) writing.remove();
      setWriting(null);
      const mine = askedHere;
      setStateVars({askedHere: false});
      if (e.failed) aside(tr("failure: {why}", {why: e.failed}));
      else if (e.speak) speak(e.text, e.channel, true);
      else if (mine) speak(e.text, e.channel);
      else if (e.text) startAgentSubtitles(e.text, true);
    }
    else if (e.kind === "overheard") aside(tr("heard «{text}» — {why}", {text: e.text, why: WHY[e.why] || tr("no name, not answering")}));
    else if (e.kind === "phase") {
      setStateVars({phase: e.phase});
      show();
      if (e.phase === "speaking" && askedAt) {
        speeds.push(e.at - askedAt);
        if (speeds.length > 20) speeds.shift();
        setStateVars({askedAt: null});
        spark();
      }
    }
    else if (e.kind === "around") refresh();
    else if (e.kind === "cannot") aside(tr("cannot: {what} ({why})", {what: e.what, why: e.why}));
    else if (e.kind === "verb") step(e);
    else if (e.kind === "control" && e.channel === "web" && e.name === "aloud" && (!e.part || e.part === getWebPid())) setAloud(e.value);
    else if (e.kind === "sources") emit("sources", e);
    else if (e.kind === "mind") emit("mind", e);
    else if (e.kind === "update") drawUpdate(e);
    else if (e.kind === "feature") emit("feature", e);
    else if (e.kind === "task") noteTask(e);

    if (["task", "permission", "permission_closed", "question", "question_closed", "approval", "approval_closed", "control", "usage", "said", "key", "halted", "part"].includes(e.kind)) refresh();
  };
  stream.onerror = () => {
    const lost = tr("no connection to heare");
    $("face").setAttribute("class", "face off");
    if ($("mob-face")) $("mob-face").setAttribute("class", "face off");
    for (const f of document.querySelectorAll(".feed-empty .emptyface .face"))
      f.setAttribute("class", "face off");
    $("nowtext").textContent = lost;
  };
  stream.onopen = () => { knock(); refresh(); };
  $("say").onsubmit = ev => {
    ev.preventDefault();
    const text = $("text").value.trim();
    if (!text && !getPending().length) return;
    $("text").value = "";
    ask(text);
  };
  loadSessions().catch(() => {});
  loadPins();
  refresh(); setInterval(refresh, 15000);
  loadMachines(); setInterval(loadMachines, 15000);
} else {
  $("say").onsubmit = ev => { ev.preventDefault(); toast(tr("This is a mock")); };
  const { demo } = await import("./ui/demo.js");
  demo({
    setDemoState(next) {
      setSession(next.session);
      setSessionList(next.sessionList);
      setStateVars({voice: next.voice, webPid: next.webPid, phase: next.phase, state: next.state});
      setPinState(next.pinState);
      setMachineList(next.machineList);
      noteActivity(next.activity.what);
    },
    setChatTitle, drawChatRows, feedClear, feedAppend, msgEl, feedToEnd,
    parts, dockRender, show, drawTopbar, drawLast, dockMeasure,
  });
}
