"""Unified 1-process entrypoint for ``heare-hands``.

Runs the isolated ``native_hands`` and ``cli_hands`` components concurrently
inside a single OS process while keeping their modules decoupled.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from heare import keys, layout, logs
from heare.cli_hands import RESTART, _agent_login, _store_key
from heare.cli_hands import run as run_cli
from heare.config import Settings
from heare.core.i18n import _
from heare.native_hands import run as run_native


async def _run_cli_forever(settings: Settings | None = None) -> int:
    while (code := await run_cli(settings)) == RESTART:
        logs.say(_("hands: new settings, starting again"))
    return code


async def run_all(settings: Settings | None = None) -> int:
    """Run both isolated hand parts concurrently in one process."""
    native_code, cli_code = await asyncio.gather(
        run_native(settings),
        _run_cli_forever(settings),
    )
    return int(native_code or cli_code)


def main() -> int:
    parser = argparse.ArgumentParser(prog="heare-hands")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command")
    key = sub.add_parser("key", help=_("save the agent's token on this machine"))
    key.add_argument("name", choices=keys.NAMES)
    sub.add_parser("login", help=_("sign the agent in to its own home"))
    args = parser.parse_args()
    if args.command == "key":
        return _store_key(args.name)
    if args.command == "login":
        return _agent_login()
    logs.setup(args.verbose)
    layout.settle()
    try:
        return asyncio.run(run_all())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
