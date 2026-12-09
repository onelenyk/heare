"""The hands entrypoint: the native hands on this machine.

The omp-backed CLI hands are no longer started here. They remain a separate
legacy entrypoint only for an explicit fallback while the native path settles.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from heare import layout, logs
from heare.native_hands import run as run_native


async def run_all(settings: object | None = None) -> int:
    return int(await run_native(settings))


def main() -> int:
    parser = argparse.ArgumentParser(prog="heare-hands")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    logs.setup(args.verbose)
    layout.settle()
    try:
        return asyncio.run(run_all())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
