"""Architectural boundary tests for sasori.core."""

from __future__ import annotations

import ast
from pathlib import Path

CORE_DIR = Path(__file__).resolve().parents[1] / "core"

FORBIDDEN_FRAMEWORKS: frozenset[str] = frozenset(
    {
        "fastapi",
        "langgraph",
        "langchain",
        "sqlalchemy",
        "redis",
        "arq",
        "mcp",
        "langfuse",
        "aiohttp",
        "httpx",
        "pydantic",
    }
)


def _top_level_imports(path: Path) -> set[str]:
    """Return all top-level package names imported by a Python source file."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found


def test_sasori_core_has_zero_external_framework_imports() -> None:
    """Every module under sasori/core/ must remain free of external framework imports."""
    py_files = sorted(
        path for path in CORE_DIR.rglob("*.py") if "__pycache__" not in path.parts
    )
    assert py_files, f"Expected Python files under {CORE_DIR}"

    violations: list[str] = []
    for path in py_files:
        forbidden = sorted(_top_level_imports(path) & FORBIDDEN_FRAMEWORKS)
        if forbidden:
            violations.append(f"{path.relative_to(CORE_DIR)}: {forbidden}")

    assert not violations, f"sasori/core/ imports forbidden frameworks: {violations}"
