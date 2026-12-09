"""The hands body: the one line it shows of the stream, and how it starts."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

from heare import cli_hands as hands, keys
from heare.config import Settings
from heare.reach import agents

FAKE = [sys.executable, str(Path(__file__).with_name("fake_omp.py"))]
KNOWN = agents.Known("fake", sys.executable, tuple(FAKE), "нічого не робить")


def test_hands_skills_say_what_they_do_and_who_asks():
    from heare.api import skills

    meta = {s["name"]: (s.get("tier"), s.get("approval")) for s in hands._CLI_SKILLS}
    assert meta == {
        "code": ("exec", "part"),
        "review": ("write", "brain"),
        "steer": ("exec", "part"),
        "followup": ("exec", "part"),
        "interrupt": ("exec", "part"),
        "stop": ("exec", "part"),
        "status": ("read", "none"),
        "wait": ("read", "none"),
        "recent": ("read", "none"),
    }
    # The knock keeps the part's own metadata: name, effect, tier, approval.
    kept = {s["name"]: s for s in skills.checked(hands._CLI_SKILLS)}
    assert kept["code"]["tier"] == "exec" and kept["code"]["approval"] == "part"
    assert kept["status"]["approval"] == "none"


def test_a_call_is_one_readable_line():
    assert hands._line("out", {"type": "prompt", "message": "зроби щось"}) == (
        "→ prompt · зроби щось")


def test_an_event_names_what_the_agent_is_doing():
    assert hands._line("in", {"type": "extension_ui_request", "method": "select",
                              "title": "Allow tool: bash\nCommand: ls"}) == (
        "← ask · Allow tool: bash Command: ls")
    assert hands._line("in", {"type": "tool_execution_start",
                              "toolName": "bash"}) == "← tool"


def test_a_long_line_is_cut_at_the_hands_own_width():
    line = hands._line("in", {"type": "message_update",
                              "assistantMessageEvent": {
                                  "type": "text_delta", "delta": "я" * 200}})
    assert line.endswith("…") and len(line) < 90


def test_the_price_says_what_the_turn_cost():
    assert hands._price(0.000152, 39392, 1000000) == "$0.0002 · 39k / 1M"
    assert hands._price(0.0, 0, 0) == ""
    assert hands._price(0.5, 900, 200000) == "$0.5000 · 900 / 200k"
    assert hands._price(0.0, 17_373) == "17k"


class _Answer:
    status_code = 200

    def __init__(self, data: dict) -> None:
        self._data = data

    def json(self) -> dict:
        return self._data


async def test_a_permission_is_shown_with_the_action_the_person_allowed():
    seen: list[tuple] = []

    class Wire:
        async def post(self, path, body, timeout=None):
            assert path == "/api/skills/permit"
            assert body == {"job": 7, "what": "bash: pytest", "kind": "change",
                            "detail": "pytest -q"}
            return _Answer({"allow": True, "by": "person", "why": "asked"})

    desk = hands._SkillDesk(Wire(), 7, "fix the test",
                            lambda text: None,
                            lambda *args: seen.append(args))
    allowed = await desk.permit("bash: pytest", "change", "pytest -q")

    assert allowed is True
    assert seen == [("bash: pytest", True, "person", "asked")]


class _Changed:
    """An agent whose task changed something, as far as the hands look."""

    def __init__(self, found: list[dict]) -> None:
        self._found = found

    async def changes(self) -> list[dict]:
        return self._found


_DIFF = [{"file": "note.txt", "additions": 1, "deletions": 1,
          "patch": "-a\n+b\n"}]


def test_a_card_the_agent_asks_for_is_html_or_a_link():
    assert hands._card_body({"html": "<b>x</b>", "title": "T"}) == {
        "kind": "html", "html": "<b>x</b>", "title": "T", "say": ""}
    assert hands._card_body({"url": "https://x.test"})["kind"] == "link"
    assert hands._card_body({}) == {}
    assert len(hands._card_body({"html": "x" * 50_000})["html"]) == 40_000


async def test_a_card_is_shown_and_one_sentence_is_said():
    shown: list[dict] = []

    async def show(body: dict) -> dict:
        shown.append(body)
        return {}

    said = await hands._shown_changes(_Changed(_DIFF), show)

    assert said == "Змінив note.txt: +1 −1."
    assert shown[0]["kind"] == "html"
    assert shown[0]["say"] == said


async def test_a_page_that_will_not_take_the_card_does_not_fail_the_work():
    async def show(body: dict) -> dict:
        raise RuntimeError("the page did not take it")

    said = await hands._shown_changes(_Changed(_DIFF), show)
    assert said == "Змінив note.txt: +1 −1."


async def test_work_that_changed_nothing_says_nothing_about_changes():
    called: list[dict] = []

    async def show(body: dict) -> dict:
        called.append(body)
        return {}

    assert await hands._shown_changes(_Changed([]), show) == ""
    assert called == []


def test_the_card_lists_the_agents_sessions_newest_first():
    import time as clock

    stamp = 1_794_760_000_000
    found = [{"id": "ses_1", "title": "Change b to B",
              "time": {"updated": stamp}}]

    assert hands._session_lines(found) == (
        f"{clock.strftime('%d %b %H:%M', clock.localtime(stamp / 1000))}"
        " · Change b to B")


def test_the_card_offers_the_sessions_to_continue(tmp_path, monkeypatch):
    monkeypatch.setattr(hands.runner, "login_providers", lambda binary=None: [])

    ui = _named(hands._settings_ui(_settings(tmp_path), [
        {"id": "ses_1", "title": "Change b to B",
         "time": {"updated": 1_794_760_000_000}}]))

    assert ui["session"]["value"] == ""
    assert [o["value"] for o in ui["session"]["options"]] == ["", "ses_1"]
    assert ui["session"]["options"][0]["label"] == "the last one"
    assert ui["session"]["options"][1]["label"].startswith("Change b to B · ")


def test_the_work_folder_is_a_card_setting(tmp_path):
    assert hands._setting("cwd", str(tmp_path)) == ("executor_cwd", str(tmp_path))
    assert hands._setting("cwd", "") == ("executor_cwd", "")
    assert hands._setting("cwd", str(tmp_path / "gone")) is None


def test_the_card_shows_the_work_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(hands.runner, "login_providers", lambda binary=None: [])

    ui = _named(hands._settings_ui(_settings(tmp_path)))

    assert ui["cwd"]["value"] == str(tmp_path / "work")
    assert ui["cwd"]["kind"] == "text"


def test_a_picked_session_is_a_setting_the_card_can_write():
    assert hands._setting("session", "ses_1") == ("executor_session", "ses_1")


def _shim(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o700)
    return path


def _settings(tmp_path: Path, **overrides) -> Settings:
    return Settings(
        path=tmp_path / "config.toml",
        executor_cwd=tmp_path / "work",
        **overrides,
    )


def test_the_runner_settings_become_the_agents_launch(tmp_path, monkeypatch):
    seen: dict = {}

    class Captured:
        def __init__(self, known, **kw):
            seen["known"] = known
            seen.update(kw)

    monkeypatch.setattr(hands, "Agent", Captured)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(hands.runner, "_EXTRA_DIRS", ())
    shim = _shim(tmp_path / "bin", "omp")

    settings = _settings(
        tmp_path,
        executor="omp",
        executor_binary=str(shim),
        executor_model="deepseek/deepseek-chat",
    )
    agent = hands._agent(settings, None, None)

    assert agent is not None
    assert seen["known"].name == "omp"
    assert seen["command"] == [str(shim), "--mode", "rpc", "--approval-mode", "write"]
    assert seen["model"] == "deepseek/deepseek-chat"


def test_a_missing_binary_is_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(hands.runner, "_EXTRA_DIRS", ())
    settings = _settings(tmp_path, executor="omp",
                        executor_binary="no-such-omp")
    assert hands._agent(settings, None, None) is None
    assert "no-such-omp" in capsys.readouterr().err


def test_an_unknown_runner_type_is_refused(tmp_path, capsys):
    settings = _settings(tmp_path, executor="hosted")
    assert hands._agent(settings, None, None) is None
    assert "hosted" in capsys.readouterr().err


def _named(ui: list[dict]) -> dict[str, dict]:
    return {c["name"]: c for c in ui}


def test_the_agent_signs_in_to_its_own_home(tmp_path, monkeypatch):
    seen: dict = {}

    def fake_run(argv, env=None, **kw):
        seen["argv"], seen["env"] = argv, env
        return type("Done", (), {"returncode": 0})()

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(hands.runner, "resolve", lambda binary: "/bin/true")
    monkeypatch.setattr(hands.subprocess, "run", fake_run)

    assert hands._agent_login() == 0
    assert seen["argv"] == ["/bin/true", "login"]
    assert seen["env"]["HOME"] == str(hands.runner.agent_home() / "home")


def test_the_hands_declare_their_runner_as_their_own_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(hands.runner, "_EXTRA_DIRS", ())
    monkeypatch.setattr(hands.runner, "login_providers", lambda binary=None: [
        {"id": "deepseek", "name": "DeepSeek", "authenticated": True}])
    shim = _shim(tmp_path / "bin", "omp")

    ui = _named(hands._settings_ui(_settings(tmp_path, executor="omp")))

    assert all(c["group"] == "settings" for c in ui.values())
    assert ui["type"]["kind"] == "label"
    assert ui["type"]["value"] == "omp"
    assert ui["found"]["value"] == str(shim)
    assert ui["model"]["kind"] == "text"
    assert ui["login_note"]["value"] == "deepseek"
    assert ui["login"]["kind"] == "button"
    assert "auth_env" not in ui


def test_a_key_sign_in_shows_the_key_and_whether_it_is_there(tmp_path, monkeypatch):
    monkeypatch.setattr(hands.runner, "login_providers", lambda binary=None: [])
    keys.store("ANTHROPIC_API_KEY", "stored-value")

    ui = _named(hands._settings_ui(_settings(
        tmp_path, executor="omp", executor_auth="key",
        executor_auth_env="ANTHROPIC_API_KEY")))

    assert ui["auth_env"]["value"] == "ANTHROPIC_API_KEY"
    assert ui["key"]["value"] == "present (in Keychain)"
    assert "login" not in ui


def test_a_control_becomes_a_setting_only_when_the_value_is_one_it_takes():
    assert hands._setting("type", "omp") == ("executor", "omp")
    assert hands._setting("model", " a/b ") == ("executor_model", "a/b")
    assert hands._setting("auth_env", "DEEPSEEK_API_KEY") == (
        "executor_auth_env", "DEEPSEEK_API_KEY")
    assert hands._setting("type", "hosted") is None
    assert hands._setting("type", "opencode") is None  # not a runner any more
    assert hands._setting("auth", "password") is None
    assert hands._setting("auth_env", "HOME") is None
    assert hands._setting("taking", "yes") is None
    assert hands._setting("binary", 3) is None
    assert hands._setting("mode", "auto") == ("executor_mode", "auto")
    assert hands._setting("mode", "reckless") is None


def test_taking_work_survives_a_restart(tmp_path):
    settings = _settings(tmp_path)
    assert hands._taking(settings) is True

    assert hands._take_work(settings, False) is False

    assert hands._taking(Settings(path=tmp_path / "config.toml")) is False


def test_the_check_is_one_line_per_need(tmp_path, monkeypatch):
    monkeypatch.setattr(hands.runner, "health", lambda *a: {"ok": False, "checks": [
        {"name": "binary", "ok": True, "detail": "/bin/omp"},
        {"name": "auth", "ok": False, "detail": "no sign-in"}]})

    assert hands._checks(_settings(tmp_path)) == (
        "✓ binary: /bin/omp\n✗ auth: no sign-in")


def test_a_missing_key_says_how_to_add_it_on_this_machine(tmp_path, monkeypatch):
    monkeypatch.setattr(hands.runner, "login_providers", lambda binary=None: [])
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    ui = _named(hands._settings_ui(_settings(
        tmp_path, executor="omp", executor_auth="key",
        executor_auth_env="GROQ_API_KEY")))

    assert "heare-cli-hands key GROQ_API_KEY" in ui["key"]["value"]


def test_a_key_is_kept_on_the_hands_machine(monkeypatch, capsys):
    monkeypatch.setattr(hands.getpass, "getpass", lambda prompt: " typed ")
    assert hands._store_key("ZAI_API_KEY") == 0
    assert keys.get("ZAI_API_KEY") == "typed"
    assert "typed" not in capsys.readouterr().out


def test_an_unknown_key_or_nothing_typed_is_not_kept(monkeypatch):
    monkeypatch.setattr(hands.getpass, "getpass", lambda prompt: "")
    assert hands._store_key("HOME") == 1
    assert hands._store_key("ZAI_API_KEY") == 1


def test_hands_sweep_away_sockets_of_hands_that_are_gone(tmp_path):
    import os

    gone = tmp_path / "hands-999999.sock"
    mine = tmp_path / f"hands-{os.getpid()}.sock"
    odd = tmp_path / "hands-x.sock"
    for path in (gone, mine, odd):
        path.write_text("")

    hands._sweep(tmp_path)

    assert not gone.exists()
    assert mine.exists() and odd.exists()


async def _until(check, timeout: float = 10.0) -> None:
    """Wait for the fake process's event to be handled, not for speed."""
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "the fake process never said it"
        await asyncio.sleep(0.02)


class _Desk:
    """A desk the fake omp can work against without a page."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        self.stopped = False

    def step(self, text: str) -> None:
        self.seen.append(text)

    async def permit(self, what: str, kind: str = "change",
                     detail: str = "") -> bool:
        return True

    async def ask(self, question: str) -> str:
        return "тут"


def _fake_agent(tmp_path: Path) -> agents.Agent:
    return agents.Agent(KNOWN, cwd=tmp_path, home=tmp_path,
                        command=FAKE, env=None)


def test_the_status_names_the_run_its_state_plan_and_price():
    runs = hands._Runs(None, price=lambda: "$0.0001 · 15")
    assert runs.status_text().startswith("run: —\nstate: idle\nplan:\n(none)")

    runs.run = hands._Run(run_id="run-7", task="x", plan=[
        {"content": "шукати", "status": "completed"},
        {"content": "писати", "status": "in_progress"},
    ])

    assert runs.status_text() == (
        "run: run-7\nstate: running\nplan:\n✓ шукати\n▸ писати\n"
        "usage: $0.0001 · 15")


async def test_wait_with_no_run_says_so():
    assert await hands._Runs(None).wait(0.1) == "Nothing is running."


async def test_code_during_a_run_steers_and_queues_on_the_same_run(tmp_path):
    agent = _fake_agent(tmp_path)
    desk = _Desk()
    runs = hands._Runs(agent)
    run = hands._Run(run_id="run-3", task="HANG forever", desk=desk)
    runs.begin(run, agent.run(run.task, desk))
    try:
        await _until(lambda: desk.seen)

        assert await runs.code("use the cache", mode="steer") \
            == "Steered run run-3."
        await _until(lambda: any("steer · use the cache" in s for s in desk.seen))

        assert await runs.code("then run the tests", mode="followup") \
            == "Queued for after run run-3."
        await _until(lambda: any("followup · then run the tests" in s
                                 for s in desk.seen))

        assert (await runs.wait(0.05)).startswith("run: run-3\nstate: running")
    finally:
        assert await runs.stop() == "Stopping active task."
        assert run.state == "stopped"
        await agent.close()


async def test_code_interrupt_stops_the_old_run_and_asks_for_a_new_one(tmp_path):
    agent = _fake_agent(tmp_path)
    desk = _Desk()
    runs = hands._Runs(agent)
    run = hands._Run(run_id="run-4", task="HANG forever", desk=desk)
    runs.begin(run, agent.run(run.task, desk))
    try:
        await _until(lambda: desk.seen)

        assert await runs.code("start over", mode="interrupt") is None
        await asyncio.wait({run.task_obj}, timeout=10)
        assert run.state == "stopped"
        assert (await runs.wait(0.1)).startswith("run: run-4\nstate: stopped")
    finally:
        await agent.close()


async def test_interrupt_cancels_the_run_and_names_it(tmp_path):
    agent = _fake_agent(tmp_path)
    desk = _Desk()
    runs = hands._Runs(agent)
    run = hands._Run(run_id="run-5", task="HANG forever", desk=desk)
    runs.begin(run, agent.run(run.task, desk))
    try:
        await _until(lambda: desk.seen)

        assert await runs.interrupt() == "Interrupted run run-5."
        assert run.state == "stopped"
        assert await runs.interrupt() == "No task is running."
    finally:
        await agent.close()


async def test_verify_records_the_exit_and_the_tail(tmp_path):
    tests, ok, tail = await hands._verify(tmp_path, "true")
    assert ok is True
    assert tests[0]["command"] == "true" and tests[0]["exit"] == 0

    tests, ok, tail = await hands._verify(tmp_path, "false")
    assert ok is False
    assert tests[0]["exit"] == 1


async def test_review_rejects_the_exact_patch_and_accepts_without_touching(
    tmp_path: Path,
) -> None:
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    subprocess.run(
        ["git", "-c", "user.name=Eval", "-c", "user.email=eval@example.com",
         "init", "-q"], cwd=repo, check=True,
    )
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Eval", "-c", "user.email=eval@example.com",
         "commit", "-q", "-m", "seed"], cwd=repo, check=True,
    )
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    found = agents._git_changes(repo)
    run = hands._Run(run_id="run-7", task="fix", state="done", changes=found)
    runs = hands._Runs(_fake_agent(repo))
    runs.run = run

    assert "Accepted" in await runs.review("accept", "run-7")
    # Rejecting a different run must not touch this one.
    assert "No run" in await runs.review("reject", "run-8")
    assert "def add(a, b):\n    return a + b\n" == (repo / "calc.py").read_text()

    assert "reverted" in await runs.review("reject", "run-7")
    assert (repo / "calc.py").read_text() == "def add(a, b):\n    return a - b\n"
    assert run.result["review"] == "rejected" and run.result["verified"] is False
