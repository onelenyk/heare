from __future__ import annotations

import subprocess
from dataclasses import dataclass

from pydantic import BaseModel, Field


class ShellInput(BaseModel):
    command: str = Field(..., description="Shell command to execute on the agent's machine.")
    timeout_s: float = Field(30.0, description="Timeout in seconds before the command is killed.")
    cwd: str = Field("", description="Optional working directory for the command.")


@dataclass
class ShellResult:
    stdout: str
    stderr: str
    exit_code: int


def run_shell(command: str, timeout_s: float = 30.0, cwd: str = "") -> ShellResult:
    try:
        completed = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            cwd=cwd or None,
        )
    except subprocess.TimeoutExpired as exc:
        stderr = f"timed out after {timeout_s}s"
        if exc.stdout is not None:
            stdout = exc.stdout.decode() if isinstance(exc.stdout, bytes) else exc.stdout
        else:
            stdout = ""
        return ShellResult(stdout=stdout, stderr=stderr, exit_code=124)
    except OSError as exc:
        return ShellResult(stdout="", stderr=str(exc), exit_code=127)

    return ShellResult(
        stdout=completed.stdout or "",
        stderr=completed.stderr or "",
        exit_code=completed.returncode,
    )


SHELL_TOOL = {
    "name": "shell",
    "description": "Run a shell command on the agent's machine with full access.",
    "inputSchema": ShellInput.model_json_schema(),
    "impl": run_shell,
}
