import { $, el, tr } from "./core.js";

/* The demo's little cube: drawn here, so the card works with no network. */
const VERTS = [[-1,-1,-1],[1,-1,-1],[1,1,-1],[-1,1,-1],[-1,-1,1],[1,-1,1],[1,1,1],[-1,1,1]];
const EDGES = [[0,1],[1,2],[2,3],[3,0],[4,5],[5,6],[6,7],[7,4],[0,4],[1,5],[2,6],[3,7]];
let cubeGames = [];
export function registerCubeGame(g) { cubeGames.push(g); }
export function unregisterCubeGame(g) { cubeGames = cubeGames.filter(x => x !== g); }
export function drawCube(g) {
  const canvas = g.canvas, ctx = g.ctx;
  const dpr = Math.min(devicePixelRatio || 1, 2);
  const w = canvas.clientWidth || 600, h = canvas.clientHeight || 300;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const a = g.angle, b = g.angle * .62;
  const cy = Math.cos(a), sy = Math.sin(a), cx = Math.cos(b), sx = Math.sin(b);
  const s = Math.min(w, h) * .26;
  const pts = VERTS.map(([x, y, z]) => {
    const x1 = x * cy - z * sy, z1 = x * sy + z * cy;
    const y1 = y * cx - z1 * sx, z2 = y * sx + z1 * cx;
    const k = 1 / (1 + z2 * .16);
    return [w / 2 + x1 * s * k, h / 2 + y1 * s * k, z2];
  });
  ctx.lineWidth = 1.4;
  ctx.strokeStyle = "rgba(157,124,255,.85)";
  ctx.shadowColor = "rgba(157,124,255,.55)";
  ctx.shadowBlur = 12;
  for (const [i, j] of EDGES) {
    ctx.beginPath(); ctx.moveTo(pts[i][0], pts[i][1]); ctx.lineTo(pts[j][0], pts[j][1]); ctx.stroke();
  }
  ctx.shadowBlur = 0;
  ctx.fillStyle = "rgba(236,232,226,.75)";
  for (const p of pts) { ctx.beginPath(); ctx.arc(p[0], p[1], 1.7, 0, Math.PI * 2); ctx.fill(); }
}
export function initGames() {
  document.querySelectorAll("#flow .game").forEach(card => {
    const canvas = card.querySelector("canvas");
    if (!canvas || canvas.dataset.on) return;
    canvas.dataset.on = "1";
    const g = {card, canvas, ctx: canvas.getContext("2d"), playing: false, angle: .7};
    cubeGames.push(g);
    const overlay = card.querySelector(".gameover");
    const play = card.querySelector("[data-play]");
    if (play) play.addEventListener("click", ev => {
      ev.stopPropagation();
      g.playing = true; card.classList.add("playing");
      if (overlay) overlay.hidden = true;
    });
    canvas.addEventListener("click", () => { g.playing = !g.playing; });
    drawCube(g);
  });
}
function cubeLoop() {
  for (const g of cubeGames) if (g.playing) { g.angle += .012; drawCube(g); }
  requestAnimationFrame(cubeLoop);
}
requestAnimationFrame(cubeLoop);

/* The generated screens the mock has always had: a chat screen and a
   landscape, drawn, so the feed shows what a card looks like. */
function screenArt(uid) {
  return `<svg viewBox="0 0 640 360" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
    <defs>
      <linearGradient id="g${uid}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#1d1a25"/><stop offset="1" stop-color="#0f0e14"/></linearGradient>
      <linearGradient id="a${uid}" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#9d7cff"/><stop offset="1" stop-color="#6fb8d9"/></linearGradient>
    </defs>
    <rect width="640" height="360" fill="url(#g${uid})"/>
    <rect x="18" y="18" width="148" height="324" rx="14" fill="#1c1a21" stroke="#302c37"/>
    <rect x="38" y="38" width="42" height="42" rx="12" fill="none" stroke="#9d7cff" stroke-width="2"/>
    <rect x="49" y="54" width="7" height="12" rx="3.5" fill="#9d7cff"/><rect x="62" y="54" width="7" height="12" rx="3.5" fill="#9d7cff"/>
    <rect x="38" y="96" width="96" height="7" rx="3.5" fill="#ece8e2" opacity=".72"/>
    <rect x="38" y="112" width="62" height="6" rx="3" fill="#302c37"/>
    <rect x="38" y="140" width="108" height="34" rx="8" fill="#242029"/>
    <rect x="38" y="182" width="108" height="34" rx="8" fill="#242029"/>
    <rect x="38" y="224" width="108" height="34" rx="8" fill="#242029"/>
    <rect x="48" y="152" width="54" height="6" rx="3" fill="#96909e"/>
    <rect x="48" y="194" width="42" height="6" rx="3" fill="#96909e"/>
    <rect x="48" y="236" width="60" height="6" rx="3" fill="#96909e"/>
    <rect x="180" y="18" width="442" height="324" rx="14" fill="#16141b" stroke="#302c37"/>
    <rect x="180" y="18" width="442" height="46" rx="14" fill="#1c1a21"/>
    <circle cx="204" cy="41" r="8" fill="none" stroke="#9d7cff" stroke-width="1.6"/>
    <rect x="222" y="36" width="46" height="9" rx="4.5" fill="#ece8e2" opacity=".8"/>
    <rect x="280" y="36" width="68" height="9" rx="4.5" fill="#302c37"/>
    <rect x="544" y="33" width="60" height="16" rx="8" fill="#242029" stroke="#302c37"/>
    <rect x="198" y="80" width="74" height="22" rx="11" fill="#242029" stroke="#9d7cff" stroke-opacity=".5"/>
    <rect x="282" y="80" width="62" height="22" rx="11" fill="#242029" stroke="#302c37"/>
    <rect x="354" y="80" width="86" height="22" rx="11" fill="transparent" stroke="#302c37" stroke-dasharray="3 3"/>
    <rect x="432" y="86" width="168" height="10" rx="5" fill="#302c37"/>
    <rect x="198" y="124" width="250" height="9" rx="4.5" fill="#ece8e2" opacity=".66"/>
    <rect x="198" y="142" width="300" height="9" rx="4.5" fill="#ece8e2" opacity=".4"/>
    <rect x="198" y="160" width="214" height="9" rx="4.5" fill="#ece8e2" opacity=".2"/>
    <rect x="198" y="192" width="250" height="98" rx="12" fill="#1c1a21" stroke="#302c37"/>
    <rect x="214" y="208" width="52" height="7" rx="3.5" fill="#96909e"/>
    <rect x="214" y="226" width="72" height="22" rx="5" fill="#ece8e2" opacity=".78"/>
    <rect x="214" y="258" width="160" height="6" rx="3" fill="#302c37"/>
    <rect x="214" y="270" width="118" height="6" rx="3" fill="#302c37"/>
    <rect x="468" y="124" width="132" height="12" rx="6" fill="#9d7cff" opacity=".85"/>
    <rect x="468" y="146" width="132" height="12" rx="6" fill="#302c37"/>
    <rect x="468" y="192" width="132" height="98" rx="12" fill="#1c1a21" stroke="#302c37"/>
    <rect x="484" y="208" width="100" height="7" rx="3.5" fill="#96909e"/>
    <rect x="484" y="226" width="72" height="7" rx="3.5" fill="#302c37"/>
    <rect x="484" y="246" width="82" height="7" rx="3.5" fill="#302c37"/>
    <rect x="484" y="266" width="56" height="7" rx="3.5" fill="#302c37"/>
    <rect x="198" y="306" width="406" height="22" rx="11" fill="#1c1a21" stroke="#302c37"/>
    <rect x="210" y="314" width="120" height="6" rx="3" fill="#302c37"/>
    <circle cx="590" cy="317" r="7" fill="url(#a${uid})"/>
  </svg>`;
}
function landscapeArt(uid) {
  return `<svg viewBox="0 0 640 360" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
    <defs>
      <linearGradient id="sky${uid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#2a2033"/><stop offset=".55" stop-color="#4a2f3f"/><stop offset="1" stop-color="#c07a57"/></linearGradient>
      <linearGradient id="m1${uid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#3a3244"/><stop offset="1" stop-color="#201c28"/></linearGradient>
      <linearGradient id="m2${uid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#26212f"/><stop offset="1" stop-color="#15121a"/></linearGradient>
    </defs>
    <rect width="640" height="360" fill="url(#sky${uid})"/>
    <circle cx="492" cy="104" r="34" fill="#f1c58d" opacity=".9"/>
    <path d="M0 236 L110 138 L198 224 L294 120 L420 236 L512 168 L640 240 V360 H0Z" fill="url(#m1${uid})"/>
    <path d="M294 120 L330 160 L310 158 L338 196 L294 150 L260 186 L282 156 L266 158Z" fill="#efe6e0" opacity=".85"/>
    <path d="M0 286 L132 210 L248 292 L372 208 L500 292 L640 226 V360 H0Z" fill="url(#m2${uid})"/>
    <path d="M0 300 H640 V360 H0Z" fill="#100e14"/>
    <path d="M0 302 L200 296 L380 306 L640 296" stroke="#5c4a56" stroke-width="1.5" fill="none" opacity=".5"/>
    <rect x="0" y="330" width="640" height="30" fill="#0c0b10" opacity=".8"/>
  </svg>`;
}
const svgSrc = svg => "data:image/svg+xml;utf8," + encodeURIComponent(svg.replace(/^<svg /, '<svg xmlns="http://www.w3.org/2000/svg" '));
export const DEMO_PAGE_PID = "window@demo";
/* The demo's details: one turn, so the timeline and the prompt bits can be
   looked at without a model call. */
export const DEMO_CONTEXT = {
  limit: 70000,
  turns: [{
    at: Date.now() / 1000,
    messages: [
      {role: "system", content: `[system]
You are heare: a voice in the room, not a window to open. You decide when to answer.

[persona]
Your name is Doka. You speak Ukrainian, briefly, and never formal.

[laws]
Never pretend to have done what you did not. Ask before changing the world.

[memory]
The person lives in Burshtyn. The dentist is on Thursday at 10:00.

[the canvas]
The page shows what is better seen than heard: a table, a weather card, a picture.

[the conversation]
Six turns; the last one asked about the weather.`},
      {role: "user", content: "What is the weather in Burshtyn? And remind me about the meeting."},
      {role: "assistant", content: "It is +1° in Burshtyn, feels like −2°. The meeting is at 13:30."},
    ],
    verbs: [
      {function: {name: "show", description: "Put a card in the chat.", parameters: {properties: {html: {}, title: {}, say: {}, width: {}}}}},
      {function: {name: "show_link", description: "Show a web link as a card.", parameters: {properties: {url: {}, title: {}, say: {}}}}},
      {function: {name: "show_media", description: "Show a file from this conversation.", parameters: {properties: {file: {}, kind: {}, title: {}, say: {}}}}},
    ],
  }],
  tasks: [],
};


const weatherHTML = `<div class="wx">
  <div><div class="wx-city">${tr("Burshtyn")}</div><div class="wx-temp">+1°</div><div class="wx-cond">${tr("cloudy · feels like −2°")}</div></div>
  <div class="wx-badge">${tr("now")}</div>
  <div class="wx-rows">
    <div class="wx-row"><span>${tr("wind")}</span><b>6 ${tr("km/h")}</b></div>
    <div class="wx-row"><span>${tr("humidity")}</span><b>81%</b></div>
    <div class="wx-row"><span>${tr("pressure")}</span><b>748 ${tr("mm")}</b></div>
  </div>
  <div class="wx-foot">${tr("updated {time} · source: weather", {time: "21:17"})}</div>
</div>`;
const tableHTML = `<table class="tbl"><thead><tr><th>${tr("Was")}</th><th>${tr("Became")}</th></tr></thead><tbody>
  <tr><td>${tr("A separate board")}</td><td>${tr("A chat and a pinned dock")}</td></tr>
  <tr><td>${tr("A canvas grid")}</td><td>${tr("Artifacts as messages")}</td></tr>
  <tr><td>${tr("Part cards and chips")}</td><td>${tr("One carousel of the body")}</td></tr>
  <tr><td>${tr("The Context tab")}</td><td>${tr("Details in the system column")}</td></tr>
</tbody></table>`;

/* The demo's body and fleet: the same shapes the brain reports, so the
   carousel and the machines can be looked at with no parts connected. */
export const DEMO_BODIES = {
  voice: {
    channel: "voice", state: "approved", host: "this Mac", version: "0.9.16",
    about: "listens and speaks", info: tr("microphone · level 3 of 5"), foot: tr("listening") + " · " + tr("{h} h", {h: 2}),
    started: Date.now() / 1000 - 7200,
    values: {state: "on", mic: true, hear: false, volume: .4,
             trouble: tr("14:55 the brain rejected the key (403)")},
    ui: [
      {kind: "label", head: true, name: "state", value: "on"},
      {kind: "toggle", name: "mic", label: tr("Microphone")},
      {kind: "toggle", name: "hear", label: tr("Hear the answer")},
      {kind: "slider", name: "volume", label: tr("Volume"), min: 0, max: 1, step: .05},
    ],
  },
  eyes: {
    channel: "eyes", state: "approved", host: "this Mac", version: "0.9.16",
    about: "what is in front", info: "Safari · Xcode", foot: tr("updated {for} ago", {for: tr("{m} min", {m: 2})}),
    started: Date.now() / 1000 - 3600,
    values: {state: "2 windows", screen: true, around: true},
    ui: [
      {kind: "label", head: true, name: "state", value: tr("2 windows")},
      {kind: "toggle", name: "screen", label: tr("See the screen")},
      {kind: "toggle", name: "around", label: tr("See around")},
      {kind: "button", name: "refresh", label: tr("Refresh now")},
    ],
  },
  opencode: {
    channel: "opencode", state: "approved", host: "this Mac", version: "0.9.16",
    about: "an agent acts in the system", info: tr("tests · step 2 of 4"), foot: "opencode · 2 " + tr("steps"),
    started: Date.now() / 1000 - 900,
    values: {state: "1 task", allow: true, quiet: false},
    ui: [
      {kind: "label", head: true, name: "state", value: tr("1 task")},
      {kind: "toggle", name: "allow", label: tr("Allow actions")},
      {kind: "toggle", name: "quiet", label: tr("Tests without asking")},
      {kind: "button", name: "run", label: tr("Run the tests")},
    ],
  },
  [DEMO_PAGE_PID]: {
    channel: "web", state: "approved", host: "this Mac", version: "0.9.16",
    about: "a page in the browser", info: tr("2 tabs · 1 phone"), foot: "Chrome · 127.0.0.1",
    started: Date.now() / 1000 - 600,
    values: {state: "this window", browser: "Chrome"},
    ui: [
      {kind: "label", head: true, name: "state", value: tr("this window")},
      {kind: "label", name: "browser", label: tr("This window"), value: "Chrome"},
      {kind: "button", name: "disconnect", label: tr("Disconnect this window")},
      {kind: "button", name: "new", label: tr("New window")},
    ],
  },
  sources: {
    channel: "sources", state: "approved", host: "this Mac", version: "0.9.16",
    about: "the weather and more", info: tr("Burshtyn") + " · +1°", foot: tr("updated {for} ago", {for: tr("{m} min", {m: 5})}),
    started: Date.now() / 1000 - 1800,
    values: {state: "weather", weather: true, rates: true},
    ui: [
      {kind: "label", head: true, name: "state", value: tr("weather")},
      {kind: "toggle", name: "weather", label: tr("Weather")},
      {kind: "toggle", name: "rates", label: tr("Exchange rates")},
      {kind: "button", name: "refresh", label: tr("Refresh the sources")},
    ],
  },
};
export const DEMO_MACHINES = [
  { pid: "machine@mac", name: "this Mac", alias: tr("this Mac"), brain: true, keyed: true,
    reported: true, state: "online", version: "0.9.16", platform: "macOS",
    parts: [
      {name: "voice", channel: "voice", on: true, pids: ["voice"], state: "unwell",
       why: tr("the brain rejected this machine's key (403) — it may be paired with another brain")},
      {name: "eyes", channel: "eyes", on: true, pids: ["eyes"]},
      {name: "hands", channel: "opencode", on: true, pids: ["opencode"]},
      {name: "page", channel: "web", on: true, pids: [DEMO_PAGE_PID]},
      {name: "sources", channel: "sources", on: true, pids: ["sources"]},
    ] },
  { pid: "machine@mbp", name: "MacBook", alias: "MacBook", brain: false, keyed: true,
    reported: true, state: "online", version: "0.9.16", platform: "macOS",
    parts: [
      {name: "voice", channel: "voice", on: true},
      {name: "hands", channel: "opencode", on: false},
    ] },
];

/* The mock's own conversation, in three sessions: the thing to look at
   when the real feed is quiet, and the shape every reply aims at. */
export const DEMO_FEED = [
  { id: "demo/1", who: "me", time: "21:14", text: tr("What is the weather in Burshtyn? And remind me about the meeting.") },
  { id: "demo/2", who: "it", time: "21:14", html: `<p>${tr("It is +1° in Burshtyn, feels like −2°. Wind 6 km/h. Here is the card — pinned, so it stays at hand.")}</p>` },
  { id: "demo/3", who: "it", time: "21:14", kind: "html", artifact: {label: "weather", title: tr("Weather") + " · " + tr("Burshtyn")}, html: weatherHTML },
  { id: "demo/4", who: "it", time: "21:15", html: `<p>${tr("The meeting is at 13:30 — the dentist. I will remind you 25 minutes before.")}</p>` },
  { id: "demo/5", who: "me", time: "21:16", text: tr("Show me what the new screen looks like.") },
  { id: "demo/6", who: "it", time: "21:16", html: `<p>${tr("Here is the mock. This is not a board any more — a chat, a pinned dock and the body beside it.")}</p>` },
  { id: "demo/7", who: "it", time: "21:16", kind: "image", title: tr("The new screen"), caption: tr("Mock · 11 November"), src: svgSrc(screenArt("scr")) },
  { id: "demo/8", who: "it", time: "21:17", kind: "step", text: tr("hands · building the mock · step 2 of 3") },
  { id: "demo/9", who: "it", time: "21:17", html: `<p>${tr("And a short audio — how it sounds.")}</p>` },
  { id: "demo/10", who: "it", time: "21:17", kind: "audio", title: tr("Voice") + " · 0:12", src: "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=" },
  { id: "demo/11", who: "it", time: "21:17", kind: "video", title: tr("Demo") + " · " + tr("The new screen"), vlabel: tr("Demo") + " · 0:24", vtime: tr("{s} s", {s: 24}), src: "data:video/mp4;base64,AAAAHGZ0eXBpc29tAAACAGlzb21pc28ybXA0MQAAAAhmcmVlAAAAAG1kYXQ=", poster: svgSrc(screenArt("vid")), lead: `<p>${tr("And a short video — how it moves.")}</p>` },
  { id: "demo/12", who: "it", time: "21:18", kind: "game", title: tr("Cube") + " · 3D", wide: true, lead: `<p>${tr("And a small 3D game. Such things live in the chat too — in a sandbox, paused off screen.")}</p>` },
  { id: "demo/13", who: "it", time: "21:18", kind: "link", artifact: {title: tr("heare design system"), url: "https://heare.local/design", host: "heare.local/design"}, lead: `<p>${tr("A link to the design system — so it is not all in my head.")}</p>` },
  { id: "demo/14", who: "it", time: "21:19", kind: "html", artifact: {label: "table", title: tr("What changes")}, html: tableHTML, lead: `<p>${tr("And the table: what goes away from the old screen.")}</p>` },
  { id: "demo/15", who: "it", time: "21:19", kind: "ask", title: tr("hands ask for permission"), text: tr("Run make test in this checkout?") },
];
export const DEMO_SESSIONS = {
  demo: { title: () => tr("Today"), messages: DEMO_FEED },
  nov3: { title: () => tr("3 November"), messages: [
    { id: "nov3/1", who: "me", time: "09:12", text: tr("Show me the photo from the Carpathians.") },
    { id: "nov3/2", who: "it", time: "09:12", html: `<p>${tr("Here. It was cold, but beautiful.")}</p>` },
    { id: "nov3/3", who: "it", time: "09:12", kind: "image", title: tr("Carpathians"), caption: tr("October · 3 November"), src: svgSrc(landscapeArt("carp")) },
  ] },
  nov1: { title: () => tr("1 November"), messages: [
    { id: "nov1/1", who: "me", time: "18:40", text: tr("Remind me about the doctor.") },
    { id: "nov1/2", who: "it", time: "18:40", html: `<p>${tr("Thursday, 6 November, at 10:00. Noted.")}</p>` },
  ] },
};
export const DEMO_PINS = {
  trail: [
    { mid: "demo/3", kind: "weather", title: tr("Weather"), line: "+1° · " + tr("Burshtyn") },
    { mid: "demo/7", kind: "image", title: tr("The new screen"), line: tr("Mock · 11 November") },
    { mid: "demo/12", kind: "game", title: tr("3D game"), line: tr("cube · pause off screen") },
  ],
  shelf: [
    { mid: "nov3/1", kind: "image", title: tr("Carpathians"), line: tr("October · 3 November"), shelf: true,
      src: svgSrc(landscapeArt("pv1")),
      html: `<figure class="artifact photo"><div class="ph"><img src="${svgSrc(landscapeArt("pv1"))}" alt=""></div><figcaption class="cap">${tr("October · 3 November")}</figcaption></figure>` },
  ],
};
export function demo(ctx) {
  ctx.setDemoState({
    session: "demo",
    sessionList: [
      {id: "demo", title: tr("Today"), turns: DEMO_FEED.length},
      {id: "nov3", title: tr("3 November"), turns: DEMO_SESSIONS.nov3.messages.length},
      {id: "nov1", title: tr("1 November"), turns: DEMO_SESSIONS.nov1.messages.length},
    ],
    voice: {mic: true, speaker: false},
    webPid: DEMO_PAGE_PID,
    phase: "hearing",
    pinState: DEMO_PINS,
    state: {
      bodies: DEMO_BODIES,
      running: {version: "0.9.16"},
      parts: {executors: ["opencode"]},
      model: {provider: "deepseek", model: "deepseek-flash", wanted: "deepseek", providers: ["deepseek", "openrouter", "zai"]},
      session: {turns: DEMO_FEED.length, started: Date.now() / 1000 - 7200},
      around: {app: "Safari", present: true},
    },
    machineList: DEMO_MACHINES,
    activity: {what: "make test", at: Date.now() - 120000},
  });
  $("name").textContent = tr("Doka");
  $("sessionpick").replaceChildren(el("option", "", tr("Today")));
  $("sessionpick").value = "demo";
  $("sesslabel").textContent = tr("Today");
  ctx.setChatTitle();
  ctx.drawChatRows();
  $("modelchip").textContent = "deepseek";
  $("up").textContent = "make test · " + tr("{m} min", {m: 2});
  $("model").textContent = "deepseek · demo";
  $("hands").textContent = "demo";
  $("around").textContent = tr("quiet") + " · " + tr("you are here");
  $("session").textContent = tr("replies: {n}", {n: 6});
  ctx.feedClear();
  DEMO_FEED.forEach(m => ctx.feedAppend(ctx.msgEl(m)));
  ctx.feedToEnd();
  ctx.parts(DEMO_BODIES);
  ctx.dockRender();
  ctx.show();
  ctx.drawTopbar();
  ctx.drawLast();
  setTimeout(ctx.dockMeasure, 30);
  initGames();
}

export function demoSession(id, ctx) {
  const found = DEMO_SESSIONS[id];
  if (!found) return;
  ctx.setSession(id);
  $("sessionpick").replaceChildren(...Object.entries(DEMO_SESSIONS).map(([k, s]) => {
    const o = el("option", "", s.title()); o.value = k; return o;
  }));
  $("sessionpick").value = id;
  $("sesslabel").textContent = found.title();
  ctx.feedClear();
  found.messages.forEach(m => ctx.feedAppend(ctx.msgEl(m)));
  ctx.feedToEnd();
  initGames();
}
