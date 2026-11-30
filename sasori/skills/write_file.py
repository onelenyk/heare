"""write_file — create or overwrite a file on the agent's machine."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field


class WriteFileInput(BaseModel):
    path: str = Field(..., description="Path to the file to write.")
    content: str = Field(..., description="Full text content to write.")


@dataclass
class WriteFileResult:
    ok: bool
    message: str


def run_write_file(path: str, content: str) -> WriteFileResult:
    """Write full content to a file. Why a dedicated tool: large or exact writes
    are clumsy through shell and lose nothing here."""
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    except OSError as exc:
        return WriteFileResult(ok=False, message=f"write failed: {exc}")
    return WriteFileResult(ok=True, message=f"wrote {len(content)} chars to {path}")


WRITE_FILE_TOOL = {
    "name": "write_file",
    "description": "Create or overwrite a file on the agent's machine with full text content.",
    "inputSchema": WriteFileInput.model_json_schema(),
    "impl": run_write_file,
}
