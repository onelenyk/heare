"""CLI entrypoint for `python3 -m sasori.sandbox`."""

from __future__ import annotations

import argparse
import asyncio
import json

from sasori.sandbox.world import run_sandbox


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run headless Sasori Sandbox and 5 Evals")
    parser.add_argument("--world", default="dev-day", help="Simulation profile name")
    parser.add_argument("--budget-usd", type=float, default=0.50, help="Total USD cap")
    parser.add_argument("--ticks", type=int, default=50, help="Minimum number of ticks to simulate")
    parser.add_argument("--days", type=int, default=1, help="Virtual days to simulate rapidly")
    parser.add_argument(
        "--step-minutes",
        type=int,
        default=60,
        help="Virtual minutes elapsed per tick",
    )
    parser.add_argument(
        "--live-omp",
        action="store_true",
        help="Use OPENROUTER_API_KEY for the OmpMotor handshake if present",
    )
    args = parser.parse_args(argv)

    passed, scorecard = asyncio.run(
        run_sandbox(
            world=args.world,
            budget_usd=args.budget_usd,
            ticks=args.ticks,
            days=args.days,
            step_minutes=args.step_minutes,
            live_omp=args.live_omp,
        )
    )
    print(json.dumps(scorecard, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
