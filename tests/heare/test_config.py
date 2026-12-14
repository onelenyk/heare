"""The file is the one place every distribution agrees on a setting."""

from heare.config import DEFAULTS, Settings


def test_the_port_is_a_setting(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("api_port = 8080\n", encoding="utf-8")
    assert Settings(path).api_port == 8080


def test_without_a_file_the_port_is_the_default(tmp_path):
    assert Settings(tmp_path / "none.toml").api_port == 9790


def test_the_brain_listens_on_this_machine_only_unless_told(tmp_path):
    path = tmp_path / "config.toml"
    assert Settings(path).api_host == "127.0.0.1"
    Settings(path).set("api_host", "0.0.0.0")
    assert Settings(path).api_host == "0.0.0.0"


def test_no_default_is_named_like_a_key():
    assert all("key" not in name for name in DEFAULTS)


def test_the_outside_backup_folder_is_empty_until_named(tmp_path):
    assert Settings(tmp_path / "none.toml").backup_external_dir == ""


def test_the_outside_backup_folder_is_written_like_any_setting(tmp_path):
    path = tmp_path / "config.toml"
    Settings(path).set("backup_external_dir", "/Volumes/Copies/heare")
    assert Settings(path).backup_external_dir == "/Volumes/Copies/heare"


def test_set_writes_the_port(tmp_path):
    path = tmp_path / "config.toml"
    Settings(path).set("api_port", 8081)
    assert Settings(path).api_port == 8081


def test_the_base_is_this_machine_unless_the_file_names_another(tmp_path):
    assert Settings(tmp_path / "none.toml").base == "http://127.0.0.1:9790"


def test_a_url_in_the_file_is_where_the_brain_is(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('url = "https://heare.onelenyk.dev/"\n', encoding="utf-8")
    assert Settings(path).base == "https://heare.onelenyk.dev"


def test_a_part_knocks_with_the_machine_key_when_there_is_one(tmp_path):
    master = tmp_path / "token"
    master.write_text("master", encoding="utf-8")
    machine = tmp_path / "machine_token"
    machine.write_text("machine", encoding="utf-8")
    alone = Settings(path=tmp_path / "none.toml", api_token_file=master,
                     machine_token_file=tmp_path / "no_machine")
    paired = Settings(path=tmp_path / "none.toml", api_token_file=master,
                      machine_token_file=machine)
    assert alone.secret == "master"
    assert paired.secret == "machine"


def test_current_env_precedence_and_fail_closed(tmp_path, monkeypatch):
    from heare.config import current_env

    monkeypatch.delenv("HEARE_ENV", raising=False)
    monkeypatch.delenv("HEARE_NO_SELF_UPDATE", raising=False)
    s = Settings(path=tmp_path / "c.toml")
    assert current_env(s) == "local"

    monkeypatch.setenv("HEARE_NO_SELF_UPDATE", "1")
    assert current_env(s) == "prod"

    monkeypatch.setenv("HEARE_ENV", "dev")
    assert current_env(s) == "dev"

    monkeypatch.delenv("HEARE_ENV", raising=False)
    monkeypatch.delenv("HEARE_NO_SELF_UPDATE", raising=False)
    s.set("env", "dev")
    assert current_env(s) == "dev"

    monkeypatch.setenv("HEARE_ENV", "unknown-env")
    assert current_env(s) == "prod"
