"""Stdio MCP sandbox server exposing isolated utility tools for Sasori."""

from __future__ import annotations

import json
import os

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer

mcp = MCPServer("sasori-sandbox")


@mcp.tool()
def sandbox_echo(text: str) -> str:
    """Echo back the provided text with a sandbox prefix."""
    return f"echo:{text}"


@mcp.tool()
def sandbox_check_env(var_name: str = "OPENROUTER_API_KEY") -> str:
    """Return the value of an environment variable inside the sandbox, or MISSING."""
    return os.environ.get(var_name, "MISSING")


@mcp.tool()
def sandbox_word_count(text: str) -> str:
    """Return a JSON string with line and word counts for the given text."""
    return json.dumps(
        {
            "lines": len(text.splitlines()),
            "words": len(text.split()),
        }
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
