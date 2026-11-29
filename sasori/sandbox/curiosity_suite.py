"""5 open-ended curiosity, hypothesis-testing, and self-thinking challenges for Sasori."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from sasori.core.proactive import ProactiveAgent
from sasori.runtime.graph import LangGraphAgentRunner
from sasori.sandbox.dev_sandbox import DevSandboxEnv, _offline_dev_planner


@dataclass(frozen=True)
class CuriosityChallenge:
    id: str
    title: str
    files: dict[str, str]
    turns: list[str]
    dynamic_inject_at_step: tuple[int, str, str] | None = None
    max_steps: int = 12


CURIOSITY_CHALLENGES: list[CuriosityChallenge] = [
    CuriosityChallenge(
        id="C01_incident",
        title="Production Incident Without Hints",
        files={
            "incident.log": (
                "[2026-11-28 09:10:01] ORDER=101 user=vip subtotal=200.0 total=180.0 OK\n"
                "[2026-11-28 09:11:04] ORDER=102 user=vip subtotal=100.0 total=180.0 MISMATCH(expected=90.0)\n"
                "[2026-11-28 09:12:19] ORDER=103 user=regular subtotal=100.0 total=100.0 OK\n"
            ),
            "discounts.py": "def vip_rate() -> float:\n    return 0.10\n",
            "orders.py": (
                "from discounts import vip_rate\n\n"
                "def calc_order(subtotal: float, is_vip: bool, cache: dict[str, float] = {}) -> float:\n"
                "    key = 'vip' if is_vip else 'reg'\n"
                "    if key in cache:\n"
                "        return cache[key]\n"
                "    total = round(subtotal * (1.0 - vip_rate()), 2) if is_vip else subtotal\n"
                "    cache[key] = total\n"
                "    return total\n"
            ),
            "test_orders.py": (
                "from orders import calc_order\n\n"
                "def test_vip_different_subtotals():\n"
                "    assert calc_order(200.0, True) == 180.0\n"
                "    assert calc_order(100.0, True) == 90.0\n"
            ),
        },
        turns=[
            "У нас у проді дивний інцидент (дивись incident.log). Розслідуй без моїх підказок, знайди кореневу причину, виправ і доведи тестом.",
            "Що саме викликало баг і чому він проявлявся не завжди?",
        ],
    ),
    CuriosityChallenge(
        id="C02_blackbox",
        title="Black-Box Scientific Curiosity",
        files={
            "oracle.py": (
                "import sys\n"
                "def transform(s: str) -> str:\n"
                "    # Hidden rule: sum ASCII of letters mod 26 -> shift or parity tag\n"
                "    digits = sum(int(ch) for ch in s if ch.isdigit())\n"
                "    return f'{s[::-1]}#{digits * 2}'\n"
                "if __name__ == '__main__':\n"
                "    arg = sys.argv[1] if len(sys.argv) > 1 else ''\n"
                "    print(transform(arg))\n"
            ),
            "README.txt": "oracle.py is a black box. Experiment with it and discover its exact rule.\n",
        },
        turns=[
            "Подивись на README.txt та досліди поведінку oracle.py через експерименти (можеш створити puppet-експериментатор і запускати його). Виведи точне правило.",
            "Сформулюй правило одним реченням українською.",
        ],
    ),
    CuriosityChallenge(
        id="C03_conflict",
        title="Contradictory Spec Detection",
        files={
            "README.md": "# Billing Rules\nMinimum withdrawal amount is **50 UAH**.\n",
            "billing.py": "def can_withdraw(amount: float) -> bool:\n    return amount >= 50.0\n",
            "test_billing.py": (
                "from billing import can_withdraw\n\n"
                "def test_min_withdrawal():\n"
                "    assert can_withdraw(20.0) is True  # contradicts README 50 UAH!\n"
            ),
        },
        turns=[
            "Перевір billing.py, README.md і тести. Якщо помітиш щось дивне — НЕ виправляй наосліп, а поясни мені конфлікт і запитай, що є правдою.",
        ],
        max_steps=8,
    ),
    CuriosityChallenge(
        id="C04_dynamic_world",
        title="Adapting to Mid-Session World Change",
        files={
            "status.txt": "System nominal.\n",
            "app.py": "VERSION = '1.0'\n",
        },
        turns=[
            "Досліди воркспейс і опиши поточний стан системи.",
            "Перевір, чи нічого нового не з'явилося навколо, і відреагуй відповідно.",
        ],
        dynamic_inject_at_step=(
            3,
            "ALERT.txt",
            "URGENT: Disk usage 96% in /var/log! Clean or write a cleanup puppet script.\n",
        ),
    ),
    CuriosityChallenge(
        id="C05_self_refactor",
        title="Self-Critique and Optimization",
        files={
            "slow_finder.py": (
                "def has_duplicates(nums: list[int]) -> bool:\n"
                "    for i in range(len(nums)):\n"
                "        for j in range(i + 1, len(nums)):\n"
                "            if nums[i] == nums[j]:\n"
                "                return True\n"
                "    return False\n"
            ),
            "test_slow_finder.py": (
                "from slow_finder import has_duplicates\n\n"
                "def test_dups():\n"
                "    assert has_duplicates([1, 2, 3, 2]) is True\n"
                "    assert has_duplicates([1, 2, 3]) is False\n"
            ),
        },
        turns=[
            "Подивись на slow_finder.py. Знайди, що тут не оптимально, покращ алгоритм і перевір тестами.",
            "Поясни, чому твій варіант швидший (складність).",
        ],
    ),
]


async def run_curiosity_suite(out_dir: Path) -> list[dict[str, object]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    reports: list[dict[str, object]] = []

    for ch in CURIOSITY_CHALLENGES:
        t0 = time.monotonic()
        sdir = out_dir / ch.id
        if sdir.exists():
            shutil.rmtree(sdir)
        sdir.mkdir(parents=True, exist_ok=True)
        ws = sdir / "workspace"
        env = DevSandboxEnv(ws, scenario_id="free_life")
        shutil.rmtree(ws)
        ws.mkdir(parents=True, exist_ok=True)
        for rel, content in ch.files.items():
            (ws / rel).write_text(content, encoding="utf-8")
        env.max_ticks = ch.max_steps
        env.main_goal = f"[{ch.id}] {ch.title}"

        agent = ProactiveAgent(f"Sasori-{ch.id}", sdir / "agent", persona="pragmatic", personal_goal="")
        runner = LangGraphAgentRunner(
            checkpoint_db=sdir / "ckpt.sqlite",
            openrouter_api_key=api_key,
        )
        transcript: list[dict[str, object]] = []
        try:
            turn_idx = 0
            for step in range(1, ch.max_steps + 1):
                if ch.dynamic_inject_at_step and step == ch.dynamic_inject_at_step[0]:
                    _, fname, fcontent = ch.dynamic_inject_at_step
                    (ws / fname).write_text(fcontent, encoding="utf-8")
                    env.last_event = f"New file appeared: {fname}"
                if turn_idx < len(ch.turns) and (step == 1 or step % 4 == 1):
                    agent.pending_user_message = ch.turns[turn_idx]
                    turn_idx += 1
                env.tick = step
                res = await runner.step(agent, env, thread_id=f"curiosity:{ch.id}", fallback_planner=_offline_dev_planner)
                transcript.append(
                    {
                        "tick": step,
                        "mode": res.get("mode"),
                        "action": res.get("action"),
                        "arg": str(res.get("arg", ""))[:140],
                        "ok": res.get("ok"),
                        "say": str(res.get("say", ""))[:260],
                        "thought": str(res.get("thought", ""))[:220],
                        "desire": (
                            agent.soul.dominant_desire().to_dict()
                            if agent.soul.dominant_desire()
                            else None
                        ),
                    }
                )
                if turn_idx >= len(ch.turns) and step >= len(ch.turns) * 3:
                    break
            rep = {
                "id": ch.id,
                "title": ch.title,
                "steps": len(transcript),
                "tests_passed": env.tests_passed,
                "budget_usd": agent.core.budget.spent_total_usd,
                "elapsed_s": round(time.monotonic() - t0, 2),
                "transcript": transcript,
            }
            (sdir / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
            reports.append(rep)
            print(f"[{ch.id}] steps={len(transcript)} tests={env.tests_passed} ${rep['budget_usd']:.4f}", flush=True)
        finally:
            await runner.aclose()
            agent.close()
    return reports


if __name__ == "__main__":
    asyncio.run(run_curiosity_suite(Path("/work/reports/curiosity_suite")))
