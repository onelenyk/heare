"""Tests for the read_file / write_file skills and the skills registry."""

from __future__ import annotations

from pathlib import Path

from sasori.skills import SKILLS
from sasori.skills.read_file import run_read_file
from sasori.skills.write_file import run_write_file


def test_write_then_read_roundtrip(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "note.txt"
    w = run_write_file(str(target), "hello world\n")
    assert w.ok is True

    r = run_read_file(str(target))
    assert r.ok is True
    assert r.content == "hello world\n"


def test_read_missing_file_reports_failure(tmp_path: Path) -> None:
    r = run_read_file(str(tmp_path / "missing.txt"))
    assert r.ok is False
    assert "read failed" in r.content


def test_registry_has_one_shape_for_all_tools() -> None:
    """Every skill exposes {name, description, params, impl} in one shape."""
    names = {t["name"] for t in SKILLS}
    assert names == {"shell", "read_file", "write_file"}

    for tool in SKILLS:
        for key in ("name", "description", "params", "impl"):
            assert key in tool, f"{tool.get('name')} missing {key}"
        assert callable(tool["impl"])
        assert "properties" in tool["params"].model_json_schema()


def test_shell_is_present_in_registry() -> None:
    """The shell tool — the agent's primary hand — is in the registry."""
    shell = next(t for t in SKILLS if t["name"] == "shell")
    assert "command" in shell["params"].model_json_schema()["properties"]
