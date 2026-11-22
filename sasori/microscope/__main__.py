"""CLI entrypoint for `python3 -m sasori.microscope`."""

from __future__ import annotations

import argparse
from pathlib import Path

from sasori.microscope.server import create_microscope_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only Web Microscope for Sasori instances")
    parser.add_argument(
        "--target",
        type=Path,
        default=Path("/tmp/sasori-runs/live-latest"),
        help="Path to an instance/ or sandbox run directory",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args(argv)

    server = create_microscope_server(args.target, host=args.host, port=args.port)
    actual_port = server.server_address[1]
    print(f"Sasori Microscope listening on http://{args.host}:{actual_port} (target={args.target})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
