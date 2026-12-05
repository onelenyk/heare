"""The runner table: finding the CLI and its sign-in.

Every CLI is a shell shim in ``tmp_path``; no real installer is touched and
no probe leaves the machine.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from heare import keys
from heare.reach import runner


@pytest.fixture(autouse=True)
def _sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "_EXTRA_DIRS", ())
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    (tmp_path / "home").mkdir()
    (tmp_path / "bin").mkdir()
    yield


def _shim(folder: Path, name: str, body: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(0o700)
    return path


# -- resolve and detect ----------------------------------------------------


def test_an_absolute_binary_is_taken_as_it_is(tmp_path):
    shim = _shim(tmp_path / "bin", "omp", "exit 0")
    assert runner.resolve(str(shim)) == str(shim)
    assert runner.resolve(str(tmp_path / "gone")) is None


def test_a_bare_binary_is_found_on_path(tmp_path):
    shim = _shim(tmp_path / "bin", "omp", "exit 0")
    assert runner.resolve("omp") == str(shim)


def test_a_binary_outside_path_is_found_in_the_install_dirs(tmp_path, monkeypatch):
    extra = tmp_path / "extra"
    shim = _shim(extra, "omp", "exit 0")
    monkeypatch.setattr(runner, "_EXTRA_DIRS", (str(extra),))
    assert runner.resolve("omp") == str(shim)


def test_an_unknown_binary_is_not_found():
    assert runner.resolve("no-such-runner-cli") is None


def test_detect_returns_only_known_runners_that_are_installed(tmp_path):
    shim = _shim(tmp_path / "bin", "omp", "exit 0")
    assert runner.detect() == [{"type": "omp", "binary": "omp", "path": str(shim)}]


# -- sign-in ---------------------------------------------------------------


def test_login_reports_provider_names_and_never_values(monkeypatch):
    monkeypatch.setattr(runner, "login_providers", lambda binary=None: [
        {"id": "deepseek", "name": "DeepSeek", "authenticated": True},
        {"id": "openrouter", "name": "OpenRouter", "authenticated": True},
        {"id": "anthropic", "name": "Anthropic (Claude Pro/Max)", "authenticated": False},
    ])
    state = runner.login()
    assert state["ok"] is True
    assert state["summary"] == "2 providers signed in"
    assert state["detail"] == "deepseek, openrouter"


def test_login_without_a_store_is_a_clear_no(monkeypatch):
    monkeypatch.setattr(runner, "login_providers", lambda binary=None: [])
    state = runner.login()
    assert state["ok"] is False
    assert state["summary"] == "No providers signed in"


# -- home and identity -----------------------------------------------------


def test_the_agents_home_is_its_own_and_not_the_persons(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "login_providers", lambda binary=None: [])
    person = tmp_path / "home"
    (person / ".omp").mkdir(parents=True)

    env = runner.agent_env(runner.agent_home())

    assert Path(env["HOME"]) != person
    assert Path(env["XDG_DATA_HOME"]) != person
    assert Path(env["XDG_CONFIG_HOME"]).is_dir()
    assert Path(env["HOME"]).is_dir()
    # The person's own sign-in is not ours: we have not signed in.
    assert runner.login()["ok"] is False


def test_git_keeps_the_persons_identity_in_the_agents_home(tmp_path):
    person = tmp_path / "home"
    (person / ".gitconfig").write_text(
        "[user]\n\tname = Someone\n", encoding="utf-8")

    env = runner.agent_env(runner.agent_home())

    config = Path(env["HOME"]) / ".gitconfig"
    assert "path = " + str(person / ".gitconfig") in config.read_text(
        encoding="utf-8")


def test_the_ssh_keys_are_reachable_from_the_agents_home(tmp_path):
    person = tmp_path / "home"
    (person / ".ssh").mkdir(parents=True)
    (person / ".ssh" / "id_ed25519").write_text("key", encoding="utf-8")

    env = runner.agent_env(runner.agent_home())

    assert (Path(env["HOME"]) / ".ssh").resolve() == (person / ".ssh").resolve()


# -- environment -----------------------------------------------------------


def test_a_key_is_overlaid_from_the_store(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    keys.store("DEEPSEEK_API_KEY", "stored-value")
    merged = runner.env("key", "DEEPSEEK_API_KEY")
    assert merged["DEEPSEEK_API_KEY"] == "stored-value"


def test_a_login_carries_no_provider_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-secret")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "another-secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "cloud-secret")
    merged = runner.env("login", "")
    assert "ANTHROPIC_API_KEY" not in merged
    assert "DEEPSEEK_API_KEY" not in merged
    assert "AWS_SECRET_ACCESS_KEY" not in merged
    assert "PATH" in merged and "HOME" in merged


# -- health ----------------------------------------------------------------


def _ok_agent(binary: str, env: dict[str, str]) -> runner.Check:
    return {"name": "agent", "ok": True, "detail": "omp answers"}


def test_health_reports_a_missing_binary_and_a_missing_key(monkeypatch):
    monkeypatch.setattr(runner, "_agent_check", _ok_agent)
    state = runner.health("gone-cli", "key", "ANTHROPIC_API_KEY")
    assert state["ok"] is False
    assert state["checks"][0] == {
        "name": "binary", "ok": False, "detail": "gone-cli was not found",
    }
    assert state["checks"][1]["ok"] is False
    assert "ANTHROPIC_API_KEY" in state["checks"][1]["detail"]


def test_health_is_ok_when_the_binary_the_key_and_the_agent_are_there(
    tmp_path, monkeypatch
):
    _shim(tmp_path / "bin", "omp", "exit 0")
    keys.store("ANTHROPIC_API_KEY", "stored-value")
    monkeypatch.setattr(runner, "_agent_check", _ok_agent)

    state = runner.health("omp", "key", "ANTHROPIC_API_KEY")
    assert state["ok"] is True
    assert [check["ok"] for check in state["checks"]] == [True, True, True]
    assert "stored-value" not in json.dumps(state)


def test_health_is_ok_with_omp_signed_in(tmp_path, monkeypatch):
    shim = _shim(tmp_path / "bin", "omp", "exit 0")
    monkeypatch.setattr(runner, "login_providers", lambda binary=None: [
        {"id": "deepseek", "name": "DeepSeek", "authenticated": True}])
    monkeypatch.setattr(runner, "_agent_check", _ok_agent)

    state = runner.health(str(shim), "login", "")
    assert state["ok"] is True
    assert [check["ok"] for check in state["checks"]] == [True, True, True]
