"""read_file — read a file on the agent's machine."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field


class ReadFileInput(BaseModel):
    path: str = Field(..., description="Path to the file to read.")


@dataclass
class ReadFileResult:
    content: str
    ok: bool


def run_read_file(path: str) -> ReadFileResult:
    """Read a file's UTF-8 text. Why a dedicated tool: large or exact reads are
    clumsy through shell heredocs and lose no information here."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return ReadFileResult(content=f"read failed: {exc}", ok=False)
    return ReadFileResult(content=text, ok=True)


READ_FILE_TOOL = {
    "name": "read_file",
    "description": "Read the full UTF-8 content of a file on the agent's machine.",
    "inputSchema": ReadFileInput.model_json_schema(),
    "impl": run_read_file,
}
