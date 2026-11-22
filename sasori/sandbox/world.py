"""Headless Sandbox simulator with VirtualClock (accelerated time) + OmpMotor + 5 Evals."""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from sasori.core.loop import PerceivedInput, SasoriCore
from sasori.core.state import BudgetTracker, InstanceCapsule, atomic_write_json
from sasori.motor.omp_motor import OmpMotor, OmpMotorConfig
from sasori.sandbox.evals import EvalOutcome, run_all_evals


@dataclass
class VirtualClock:
    """Accelerated simulation clock compressing days into milliseconds."""

    start_s: float = 1_700_000_000.0
    now_s: float = 1_700_000_000.0
    day: int = 1

    def advance_minutes(self, minutes: float) -> float:
        self.now_s += minutes * 60.0
        self.day = 1 + int((self.now_s - self.start_s) // 86400.0)
        return self.now_s

    def advance_hours(self, hours: float) -> float:
        return self.advance_minutes(hours * 60.0)

    @property
    def elapsed_hours(self) -> float:
        return round((self.now_s - self.start_s) / 3600.0, 2)


async def probe_omp_handshake(run_dir: Path, *, live: bool = False) -> dict[str, object]:
    """Verify real `omp --mode rpc` startup, get_state, and clean teardown inside sandbox."""
    cfg = OmpMotorConfig(
        cwd=run_dir,
        session_dir=run_dir / "omp-session",
        stderr_log=run_dir / "omp-stderr.log",
        profile="sasori-sandbox-probe",
        max_cost_usd=0.05,
        thinking_level="low",
        api_key=None if (live and os.environ.get("OPENROUTER_API_KEY")) else "dummy-sandbox-key",
        model=(
            "openrouter/google/gemini-2.5-flash-lite"
            if (live and os.environ.get("OPENROUTER_API_KEY"))
            else "openai/gpt-4o-mini"
        ),
        tools="read",
    )
    motor = OmpMotor(cfg)
    t0 = time.monotonic()
    try:
        state = await motor.start(handshake_timeout_s=10.0)
        return {
            "ok": True,
            "protocolVersion": motor.ready_info.get("protocolVersion"),
            "handshake_ms": round((time.monotonic() - t0) * 1000.0, 1),
            "session_id": state.get("sessionId"),
        }
    finally:
        await motor.stop()


async def run_sandbox(
    *,
    world: str = "dev-day",
    budget_usd: float = 0.50,
    ticks: int = 50,
    days: int = 1,
    step_minutes: int = 60,
    runs_root: Path = Path("/tmp/sasori-runs"),
    live_omp: bool = False,
) -> tuple[bool, dict[str, object]]:
    """Run an accelerated headless multi-day simulation, OmpMotor handshake, and 5 Evals."""
    run_id = f"{world}-{uuid.uuid4().hex[:8]}"
    run_dir = runs_root / run_id
    capsule = InstanceCapsule(run_dir / "instance")
    capsule.save_budget(
        BudgetTracker(
            fast_cap_usd=round(budget_usd * 0.25, 4),
            slow_cap_usd=round(budget_usd * 0.35, 4),
            motor_cap_usd=round(budget_usd * 0.40, 4),
            total_cap_usd=budget_usd,
        )
    )

    core = SasoriCore(capsule)
    clock = VirtualClock()
    day_episodes: list[tuple[str, str, float]] = []
    streamed_replies = 0
    silent_absorptions = 0

    total_ticks = max(ticks, days * 8) if days > 1 else ticks
    ticks_per_day = max(1, total_ticks // max(1, days))

    try:
        for tick in range(1, total_ticks + 1):
            is_day_end = (tick % ticks_per_day) == 0
            ts = clock.advance_minutes(float(step_minutes))

            if tick == 1:
                ev = PerceivedInput(
                    "t-1",
                    "Мене звати Ленік, сьогодні збираємо Сасорі.",
                    addressed=True,
                    created_at=ts,
                )
            elif tick == 5:
                ev = PerceivedInput(
                    "t-5",
                    "Скасували Fly.io, лишаємось на Coolify.",
                    addressed=False,
                    created_at=ts,
                )
            elif tick % 15 == 0:
                await core.run_operational_reflection(
                    "sandbox_tool_timeout",
                    f"Simulated timeout at day={clock.day} tick={tick}",
                    slow_cost_usd=0.002,
                )
                continue
            elif tick % 10 == 0:
                ev = PerceivedInput(
                    f"t-{tick}", "Який хостинг ми обрали?", addressed=True, created_at=ts
                )
            elif tick % 7 == 0:
                ev = PerceivedInput(
                    f"t-{tick}",
                    f"День {clock.day}: треба перевірити лог помилок на воркері",
                    addressed=False,
                    user_focused=True,
                    urgency=0.35,
                    created_at=ts,
                )
            else:
                ev = PerceivedInput(
                    f"t-{tick}",
                    f"День {clock.day}, крок {tick}: працюю в коді...",
                    addressed=False,
                    user_focused=True,
                    urgency=0.20,
                    created_at=ts,
                )

            day_episodes.append((ev.episode_id, ev.text, ts))
            dec = await core.handle_perceived(ev, fast_cost_usd=0.0005)
            if dec.mode == "reply":
                streamed_replies += 1
            elif dec.mode == "silent":
                silent_absorptions += 1

            if is_day_end or (days == 1 and tick % 20 == 0):
                await core.run_dream_cycle(day_episodes[-20:], slow_cost_usd=0.005)
                # Overnight 8h sleep compresses virtual time and triggers attention half-life decay
                sleep_ts = clock.advance_hours(8.0)
                core.attention.verbalize(now=sleep_ts)

        meta_proposals = core.run_meta_reflection()
        spent_usd = core.budget.spent_total_usd
    finally:
        core.close()

    omp_probe = await probe_omp_handshake(run_dir, live=live_omp)
    eval_outcomes: list[EvalOutcome] = await run_all_evals()
    all_passed = bool(omp_probe.get("ok")) and all(ev.passed for ev in eval_outcomes)

    scorecard: dict[str, object] = {
        "run_id": run_id,
        "world": world,
        "ticks": total_ticks,
        "virtual_days_simulated": max(days, clock.day),
        "virtual_hours_elapsed": clock.elapsed_hours,
        "budget_cap_usd": budget_usd,
        "budget_spent_usd": spent_usd,
        "streamed_replies": streamed_replies,
        "silent_absorptions": silent_absorptions,
        "meta_proposals": meta_proposals,
        "omp_handshake": omp_probe,
        "evals": [
            {"name": ev.name, "passed": ev.passed, "metrics": ev.metrics}
            for ev in eval_outcomes
        ],
        "all_passed": all_passed,
    }
    atomic_write_json(run_dir / "scorecard.json", scorecard)
    return all_passed, scorecard


def run_sandbox_sync(**kwargs: object) -> tuple[bool, dict[str, object]]:
    return asyncio.run(run_sandbox(**kwargs))  # type: ignore[arg-type]
