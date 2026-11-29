"""CLI entrypoint for running the Sasori FastAPI runtime via Uvicorn."""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from sasori.runtime.fastapi_app import create_fastapi_app


def main(argv: list[str] | None = None) -> None:
    """Parse CLI arguments and launch the Sasori FastAPI runtime."""
    parser = argparse.ArgumentParser(description="Run Sasori Lite FastAPI runtime")
    parser.add_argument(
        "--target",
        type=Path,
        default=Path("/tmp/sasori-arena-fresh"),
        help="Root directory for runtime state, dev sandbox, world, and checkpoints",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host")
    parser.add_argument("--port", type=int, default=8790, help="Bind port")
    parser.add_argument(
        "--openrouter",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Enable OpenRouter when OPENROUTER_API_KEY is set",
    )
    parser.add_argument(
        "--interactive",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Enable interactive DevSandbox and Mini-World endpoints",
    )
    parser.add_argument(
        "--checkpoint-db",
        type=Path,
        default=None,
        help="Optional path to SQLite checkpoint database",
    )
    args = parser.parse_args(argv)

    app = create_fastapi_app(
        args.target,
        interactive=args.interactive,
        use_openrouter=args.openrouter,
        checkpoint_db=args.checkpoint_db,
    )
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
