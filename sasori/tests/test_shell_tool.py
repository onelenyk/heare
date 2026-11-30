from sasori.skills.shell import SHELL_TOOL, run_shell


def test_echo_returns_stdout():
    result = run_shell("echo hello")
    assert result.exit_code == 0
    assert "hello" in result.stdout


def test_missing_dir_returns_nonzero():
    result = run_shell("ls /definitely-missing-dir-xyz")
    assert result.exit_code != 0
    assert result.stderr


def test_timeout_returns_124():
    result = run_shell("sleep 2", timeout_s=0.1)
    assert result.exit_code == 124
    assert "timed out" in result.stderr


def test_shell_tool_shape():
    assert SHELL_TOOL["name"] == "shell"
    assert "command" in SHELL_TOOL["params"].model_json_schema()["properties"]
