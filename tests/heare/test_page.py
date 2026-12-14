"""The page, checked without a browser: its script parses, every element it
reaches for exists, and it can draw every control the protocol names.

Two of 19 October's page faults were found only by eye; these are the
cheap checks that would have caught their kind."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

API = Path(__file__).resolve().parents[2] / "packages/heare/heare/api"
FEATURES_DIR = Path(__file__).resolve().parents[2] / "packages/heare/heare/features"
PAGE = (API / "page.html").read_text(encoding="utf-8")
JS_FILES = [
    API / "page.js",
    *sorted((API / "ui").glob("*.js")),
    *sorted(FEATURES_DIR.glob("*.js")),
]
SCRIPT = "\n".join(path.read_text(encoding="utf-8") for path in JS_FILES)
STYLE = (API / "page.css").read_text(encoding="utf-8")
# The kinds of control protocol.md §5 promises a part can declare.
KINDS = ("toggle", "slider", "choice", "label", "button", "log", "text", "terminal")


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("js_file", JS_FILES, ids=lambda p: p.name)
def test_the_script_parses(js_file: Path):
    checked = subprocess.run(
        ["node", "--input-type=module", "--check"],
        input=js_file.read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
    )
    assert checked.returncode == 0, checked.stderr


def test_every_element_the_script_reaches_for_is_in_the_page():
    wanted = set(re.findall(r'\$\("([\w-]+)"\)', SCRIPT))
    present = set(re.findall(r'\bid="([\w-]+)"', PAGE))
    assert wanted - present == set()


def test_the_mind_drawer_has_journal_and_search_before_profile():
    tabs = re.findall(r'id="mind-tab-(\w+)"', PAGE)
    assert tabs == ["facts", "reminders", "journal", "search", "profile", "sources", "backups", "skills"]
    assert ('const MIND_TABS = ["facts", "reminders", "journal", "search", '
            '"profile", "sources", "backups", "skills"]' in SCRIPT)
    for tab in ("journal", "search", "backups", "skills"):
        assert f'id="mind-panel-{tab}"' in PAGE
        assert f'aria-controls="mind-panel-{tab}"' in PAGE
        assert (f'id="mind-panel-{tab}" role="tabpanel" '
                f'aria-labelledby="mind-tab-{tab}"') in PAGE


def test_journal_and_search_share_one_item_renderer():
    assert "function mindItem(item)" in SCRIPT
    assert 'el("div", "mind-item")' in SCRIPT
    assert 'el("p", "mind-item-text"' in SCRIPT
    assert "mindStamp(item.at)" in SCRIPT
    journal = SCRIPT.split("function mindJournalLoad")[1].split("function mindSearchSubmit")[0]
    search = SCRIPT.split("function mindSearchSubmit")[1].split("function mindShow")[0]
    assert "mindItem(item)" in journal
    assert "items.map(mindItem)" in search


def test_the_mind_drawer_asks_for_journal_and_search():
    assert 'api("mind/journal?limit=80")' in SCRIPT
    assert 'api("mind/search?q=" + encodeURIComponent(q))' in SCRIPT


def test_the_journal_can_forget_an_entry_on_a_second_click():
    journal = SCRIPT.split("function mindJournalLoad")[1].split("function mindSearchSubmit")[0]
    assert 'mindAction(forget, "mind/journal/forget"' in journal
    assert 'twice(forget, tr("Forget for sure?")' in journal
    assert 'item.kind === "heard" || item.kind === "said"' in journal
    # The search tab shares mindItem, and its items carry no journal id to forget.
    item = SCRIPT.split("function mindItem")[1].split("const mindWhen")[0]
    assert "mind/journal/forget" not in item
    assert "twice(" not in item


def test_journal_and_search_say_what_happened():
    # Empty and failed states live in their panels, never in an alert.
    assert "the journal is empty." in SCRIPT
    assert "I recall nothing." in SCRIPT
    assert "the search failed" in SCRIPT
    assert "could not read the journal." in SCRIPT
    assert 'said.hidden = !text' in SCRIPT
    assert "alert(" not in SCRIPT.split("function mindItem")[1].split("function mindShow")[0]


def test_mind_refresh_keeps_search_results_and_refreshes_an_open_journal():
    refresh = SCRIPT.split("function mindLoad")[1].split("function mindClose")[0]
    assert "mindJournalLoad()" in refresh
    assert "mind-search-results" not in refresh


def test_the_drawer_styles_new_rows_within_its_own_language():
    item = STYLE.split(".mind-item {")[1].split("}")[0]
    assert "border-radius:12px" in item
    assert "var(--card-2)" in item
    text = STYLE.split(".mind-item-text {")[1].split("}")[0]
    assert "overflow-wrap:anywhere" in text
    meta = STYLE.split(".mind-item-meta {")[1].split("}")[0]
    assert "var(--mono)" in meta
    assert "#mind { width:100%; border-left:0; }" in STYLE


@pytest.mark.parametrize("kind", KINDS)
def test_the_page_draws_every_kind_of_control(kind):
    assert f'c.kind === "{kind}"' in SCRIPT


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_page_names_the_hand_that_works_and_the_one_that_asks():
    assert "t.executor" in SCRIPT
    assert "question.executor" in SCRIPT
    assert "permission.executor" in SCRIPT


def test_the_page_shows_versions_and_marks_a_part_of_another():
    # The brain's version beside its uptime; a part's in its name's tooltip,
    # and a mark when the two differ.
    assert "s.running" in SCRIPT
    assert '"v" + b.version' in SCRIPT
    assert "b.version !== brain" in SCRIPT


def test_no_browser_dialogs_the_apps_window_would_swallow():
    """The app's window does not show confirm, alert or prompt: confirm
    answers «no» in silence, so «Забути» did nothing there (24 October)."""
    found = re.findall(r"\b(?:window\.)?(confirm|alert|prompt)\s*\(", SCRIPT)
    assert not found, found


def test_the_backups_tab_makes_brings_takes_and_restores_on_a_second_click():
    tab = SCRIPT.split("/* ── «Копії»")[1].split("function mindSearchSubmit")[0]
    assert 'api("backups", {method: "POST", body: {sound: $("backup-sound").checked}})' in tab
    assert 'fetch("/api/backups/bring", {method: "POST", body: file' in tab
    assert 'take.href = "/api/backups/" + encodeURIComponent(b.name)' in tab
    assert 'twice(back, tr("Sure? I will set the current aside")' in tab
    assert '"/restore", {method: "POST"}' in tab
    assert 'if (tab === "backups") backupsLoad();' in SCRIPT


def test_a_failed_outside_copy_is_said_not_hidden_behind_a_done():
    """The local archive is the truth, the copy outside is best-effort: a
    copy that did not go must be shown, not swallowed by «done»."""
    tab = SCRIPT.split("/* ── «Копії»")[1].split("function mindSearchSubmit")[0]
    assert "if (b.external_error)" in tab
    assert "its copy outside did not: {why}" in tab
    assert "a copy is also kept at {path}" in tab and "b.external.at" in tab
    assert 'a copy is also in {folder}", {folder: d.external}' in tab


def test_after_a_restore_the_reloaded_page_opens_on_the_backups():
    """The brain restarts on a restore and the page reloads with it; the
    owner should land where they were, seeing what happened."""
    assert 'sessionStorage.setItem("heare-restoring", "1")' in SCRIPT
    assert 'if (restoring) { mindOpenDrawer(); mindShow("backups"); }' in SCRIPT
    assert "export function shut()" in SCRIPT
    assert SCRIPT.index("initSettings();") < SCRIPT.index("if (restoring)")


def test_the_page_offers_a_newer_heare_and_says_how_it_goes():
    draw = SCRIPT.split("function drawUpdate(u)")[1].split("function spark()")[0]
    assert 'api("update/install", {method: "POST"})' in draw
    assert "u.can_install" in draw and "release page" in draw
    assert "drawUpdate(s.update);" in SCRIPT
    assert 'else if (e.kind === "update") drawUpdate(e);' in SCRIPT


def test_the_stream_reconnects_and_knocks():
    """After a brain restart the page must re-knock as well as refresh: the
    registry forgot the window and a stream alone does not register it."""
    opens = [line for line in SCRIPT.splitlines() if "stream.onopen =" in line]
    assert len(opens) == 1, opens
    assert "knock()" in opens[0] and "refresh()" in opens[0]


def test_a_machine_switch_says_what_it_is_doing():
    """A switch that was just flipped must not be silenced by its own focus:
    the row shows the wish, a spinner, and which way it is moving."""
    machine = SCRIPT.split("function machineRow")[1].split("/* The fleet")[0]
    # Moving is only true while the machine is here to report it: an asleep
    # Mac said «вмикається…» for hours (16 November 2026).
    assert "const online = machine.state === \"online\";" in machine
    # A closed app is not a part that is turning on: the row says the machine
    # is away, not that the voice is starting (17 November 2026).
    assert ': !online ? tr("away")' in machine
    assert 'const canMove = Boolean(machine.reported) && online;' in machine
    assert 'const starting = canMove && part.desired === true && !connected && !bad && !cannot;' in machine
    assert 'const stopping = canMove && wish === false && (connected || part.on);' in machine
    assert 'state.prepend(el("i", "spin"))' in machine
    assert "function withTransitions" in SCRIPT
    assert "body.stopping = want === false;" in SCRIPT
    assert "all[`starting@${machine.name}-${part.name}`]" in SCRIPT
    # Only a machine that is here can be starting a part: a closed app left
    # the voice card on «вмикається…» for a day (17 November 2026).
    assert 'if (machine.state !== "online" || !machine.reported) continue;' in SCRIPT
    assert 'b.starting ? tr("starting") : b.stopping ? tr("stopping")' in SCRIPT
    assert ".pcard.stopping" in STYLE
    assert 'sw.checked = wish' in machine
    assert "function pollMachines(" in SCRIPT
    assert '!["checkbox", "radio", "button", "submit", "reset"].includes(now.type)' in SCRIPT
    assert "#bodies .spin" in STYLE


def test_the_body_counts_one_page_not_every_window():
    """Only this page is a slide; every other browser window is a chip, or
    the carousel's total moves under the hand when a tab comes or goes."""
    assert 'pid.startsWith("window@") && pid !== deps.getWebPid()' in SCRIPT
    assert 'const live = b => map[b] && ["approved", "pending"].includes(map[b].state);' in SCRIPT
    assert "b.channel === part.channel && live(pid)" in SCRIPT


def test_a_part_shows_its_error_and_the_reason():
    """A refused key is shown in two places: a strip with the keeper's full
    reason on the machine, and the part's own last error on its card."""
    assert "function repairMachine" in SCRIPT
    assert "a part did not start" in SCRIPT
    assert "ptrouble" in SCRIPT
    assert ".malert" in STYLE and ".ptrouble" in STYLE
    assert 'bad && part.why ? tr("error")' in SCRIPT
    assert "the brain rejected this machine's key" in SCRIPT


def test_the_chat_selector_is_in_the_bar():
    """The chat's name and its list live on the main screen (sidebar 2-line
    cards on desktop, dialog trigger in mobile bar)."""
    assert 'id="chatbtn"' in PAGE
    assert 'id="sessionrows"' in PAGE
    assert 'id="sessions-dialog-rows"' in PAGE
    assert "function drawSessionRows" in SCRIPT
    assert "setChatTitle();" in SCRIPT
    assert ".chatbtn" in STYLE and ".conv-2line" in STYLE


def test_the_empty_room_has_the_same_breathing_face():
    """The big face of the empty conversation follows the phase of the top
    one: hearing, thinking, speaking — not a still picture."""
    assert ".feed-empty .emptyface .face" in STYLE
    assert 'f.setAttribute("class", "face " + mood)' in SCRIPT
    assert 'f.setAttribute("class", "face off")' in SCRIPT
    assert 'animation:breathe' in STYLE


def test_what_waits_is_a_card_at_the_foot_of_the_feed():
    """A leave, a question, a running hand and a held thought are cards in
    the feed, not a hidden pult: the person can answer where they read."""
    assert 'id="hold"' in PAGE
    for name in ("permissionCard", "questionCard", "taskCard", "intentCard", "renderHold"):
        assert f"function {name}(" in SCRIPT
    assert 'hold.replaceChildren(...parts);' in SCRIPT
    assert 'if (hold && hold.parentNode === $("flow")) $("flow").insertBefore(node, hold);' in SCRIPT
    assert "#hold { display:grid;" in STYLE


def test_a_running_task_shows_its_run_plan_and_a_way_to_steer_it():
    card = SCRIPT.split("function taskCard(t)")[1].split("function intentCard")[0]
    assert "t.run_id" in card and 'tr("run {id}"' in card
    assert "t.plan" in card and 'el("details"' in card and 'tr("plan")' in card
    assert "tasks/${t.id}/steer" in card and "body: {text}" in card
    assert 'tr("Steer this run…")' in card and 'tr("steer")' in card
    assert 'tr("stop")' in card and "tasks/${t.id}/stop" in card


def test_a_message_with_a_script_runs_in_a_sealed_frame():
    """The page cannot run a card's script where it stands; a card that
    carries one is a sealed frame of its own, sized by its bridge."""
    render = SCRIPT.split('if (m.kind === "html")')[1].split("if (m.who === \"me\")")[0]
    assert "liveframe" in render and 'sandbox="allow-scripts"' in render
    assert "rawHtml" in render and "sanitizeHtml(html)" in render
    assert render.index("const live =") < render.index("html.match(")
    assert 'srcdoc="${escapeHtml(framed(' in render
    assert "#flow iframe" in SCRIPT and "#livefull iframe" in SCRIPT


def test_a_live_widget_cannot_read_memory_or_say():
    may = re.search(r"const MAY_GET = /(.*?)/;", SCRIPT).group(1)
    for forbidden in ("memory", "history", "canvas"):
        assert forbidden not in may
    assert {"system", "state", "tasks"} <= set(re.findall(r"[a-z]+", may))
    bridge = SCRIPT.split("const BRIDGE = `", 1)[1].split("<\\/script>`", 1)[0]
    assert "say" not in bridge
    html_render = SCRIPT.split('if (m.kind === "html")')[1].split('if (m.who === "me")')[0]
    assert 'sandbox="allow-scripts"' in html_render
    assert "allow-same-origin" not in html_render
    assert 'sandbox="allow-scripts"' in PAGE
    assert "allow-same-origin" not in PAGE
    assert 'heare: "say"' not in SCRIPT and 'm.heare === "say"' not in SCRIPT


def test_the_page_takes_its_name_from_the_brain():
    # Step 7a writes identity.json («Дока»); /api/state carries it in
    # model.name, so the header is not stuck on the static «heare».
    assert 'if (m.name) { $("name").textContent = m.name;' in SCRIPT


def test_a_saved_key_refills_the_providers_without_reopening():
    assert "function fillProviders()" in SCRIPT
    save = SCRIPT.split('$("save-key").onclick')[1].split('$("lang").value')[0]
    assert "refresh().then" in save and "fillProviders()" in save


def test_the_permission_card_shows_detail_and_tier_with_all_four_answers():
    card = SCRIPT.split("function permissionCard(permission)")[1].split("function approvalCard")[0]
    assert "permission.detail" in card and "permission.tier" in card
    for words in ("Allow once", "Allow for this task", "Allow for this session", "Deny"):
        assert f'tr("{words}")' in card
    for scope in ("once", "task", "session"):
        assert f'answer(true, "{scope}")' in card
    assert 'answer(false, "once")' in card


def test_the_permission_card_still_answers_an_old_payload():
    card = SCRIPT.split("function permissionCard(permission)")[1].split("function approvalCard")[0]
    assert 'tr("Allow")' in card and 'tr("Not now")' in card
    assert "} else {" in card


def _exported_symbols(source: str) -> set[str]:
    exports: set[str] = set()
    exports.update(re.findall(r"(?m)^\s*export\s+(?:async\s+)?function\s+([A-Za-z_$][\w$]*)", source))
    exports.update(re.findall(r"(?m)^\s*export\s+(?:const|let|var|class)\s+([A-Za-z_$][\w$]*)", source))
    for block in re.findall(r"(?m)^\s*export\s*\{([^}]*)\}", source):
        for item in block.split(","):
            name = re.sub(r"//.*", "", item).strip()
            if not name:
                continue
            parts = re.split(r"\s+as\s+", name)
            exports.add(parts[-1].strip())
    return exports


def test_ui_es_modules_have_valid_local_imports_and_exports():
    ui_modules = [API / "page.js", *sorted((API / "ui").glob("*.js"))]
    export_cache = {path.resolve(): _exported_symbols(path.read_text(encoding="utf-8")) for path in ui_modules}
    import_re = re.compile(r'(?m)^\s*import\s*\{([^}]*)\}\s*from\s*["\'](\.[^"\']+)["\']')

    for js_file in ui_modules:
        source = js_file.read_text(encoding="utf-8")
        for names_blob, rel_path in import_re.findall(source):
            target = (js_file.parent / rel_path).resolve()
            assert target.is_file(), f"{js_file.name}: missing import target {rel_path}"
            target_exports = export_cache.setdefault(
                target, _exported_symbols(target.read_text(encoding="utf-8"))
            )
            for item in names_blob.split(","):
                spec = re.sub(r"//.*", "", item).strip()
                if not spec:
                    continue
                imported = re.split(r"\s+as\s+", spec)[0].strip()
                assert imported in target_exports, (
                    f"{js_file.name}: '{imported}' imported from '{rel_path}' is not exported"
                )


    assert "initMedia()" in (API / "page.js").read_text(encoding="utf-8")


def test_ui_es_modules_do_not_reference_unimported_module_symbols():
    ui_modules = [API / "page.js", *sorted((API / "ui").glob("*.js"))]
    # Exported symbols whose names are distinctive enough to catch missing imports statically.
    guarded: dict[str, Path] = {}
    for mod in ui_modules:
        for sym in _exported_symbols(mod.read_text(encoding="utf-8")):
            if sym.isupper() or len(sym) >= 9:
                guarded[sym] = mod

    for js_file in ui_modules:
        src = js_file.read_text(encoding="utf-8")
        # Strip line/block comments and string/template literals to avoid false positives.
        stripped = re.sub(r"//.*?$|/\*[\s\S]*?\*/|'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:\\.|[^`\\])*`", " ", src, flags=re.M)
        local_defs = _exported_symbols(src)
        local_defs.update(re.findall(r"(?m)^\s*(?:async\s+)?function\s+([A-Za-z_$][\w$]*)", src))
        local_defs.update(re.findall(r"(?m)^\s*(?:const|let|var|class)\s+([A-Za-z_$][\w$]*)", src))
        for blk in re.findall(r"(?ms)^\s*import\s*\{([^}]*)\}\s*from\s*[\"'][^\"']+[\"']", src):
            for item in blk.split(","):
                spec = re.sub(r"//.*", "", item).strip()
                if spec:
                    local_defs.add(re.split(r"\s+as\s+", spec)[-1].strip())
        for blk in re.findall(r"\{([^{}]*)\}\s*=\s*await\s+import\(", src):
            for item in blk.split(","):
                spec = item.strip()
                if spec:
                    local_defs.add(spec.split(":")[-1].strip())
        for sym, owner in guarded.items():
            if owner == js_file or sym in local_defs:
                continue
            # Check call expressions `sym(` or uppercase constant references `SYM`.
            pattern = rf"(?<![.\w$]){re.escape(sym)}\b(?!\s*:)" if sym.isupper() else rf"(?<![.\w$]){re.escape(sym)}\s*\("
            assert not re.search(pattern, stripped), (
                f"{js_file.name}: uses '{sym}' (from {owner.name}) without importing it"
            )


def test_web_and_code_cards_are_rendered_styled_and_wired():
    chat_js = (API / "ui/chat.js").read_text(encoding="utf-8")
    media_js = (API / "ui/media.js").read_text(encoding="utf-8")
    pins_js = (API / "ui/pins.js").read_text(encoding="utf-8")
    demo_js = (API / "ui/demo.js").read_text(encoding="utf-8")

    assert 'if (m.kind === "web" && a.url) return lead + webCard(m, a);' in chat_js
    assert 'if (m.kind === "code") return lead + codeCard(m, a);' in chat_js
    assert 'class="liveframe webframe"' in chat_js
    assert "data-web-reload" in chat_js and "data-live-full" in chat_js
    assert "data-copy-code" in chat_js and 'class="codeview"' in chat_js
    for cls in ("diff-add", "diff-del", "diff-hunk"):
        assert cls in chat_js and f".codeview .{cls}" in STYLE
    assert ".liveframe.webframe" in STYLE and ".art-body.codebody" in STYLE

    assert "[data-web-reload]" in media_js and "frame.src = frame.src" in media_js
    assert 'frame.hasAttribute("src")' in media_js and 'removeAttribute("srcdoc")' in media_js
    assert 'removeAttribute("src")' in media_js

    assert "PIN_TICO.web = PIN_TICO.link;" in pins_js
    assert "PIN_TICO.code = PIN_TICO.text;" in pins_js
    assert 'web: () => tr("Web")' in pins_js and 'code: () => tr("Code")' in pins_js

    assert "show_link" not in demo_js and "show_media" not in demo_js
    assert 'name: "show"' in demo_js
