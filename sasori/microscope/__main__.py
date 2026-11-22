"""CLI entrypoint for `python3 -m sasori.microscope`."""

from __future__ import annotations

import argparse
from pathlib import Path

from sasori.microscope.server import create_microscope_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ukrainian Live Console & Microscope for Sasori")
    parser.add_argument(
        "--target",
        type=Path,
        default=Path("/tmp/sasori-runs/live-latest"),
        help="Path to an instance/ or sandbox run directory",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="Enable live chat (/api/chat) and Dreams (/api/dream) on target instance",
    )
    parser.add_argument(
        "--openrouter",
        action="store_true",
        help="Use OpenRouterFastBrain/SlowBrain when OPENROUTER_API_KEY is set",
    )
    args = parser.parse_args(argv)

    server = create_microscope_server(
        args.target,
        host=args.host,
        port=args.port,
        interactive=args.interactive,
        use_openrouter=args.openrouter,
    )
    actual_port = server.server_address[1]
    print(
        f"Sasori Microscope listening on http://{args.host}:{actual_port} "
        f"(target={args.target}, interactive={args.interactive})"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
