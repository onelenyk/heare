"""Tests for adversarial AI Tester Agent, Judge parsing, and Playground /api/run-tester."""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest

from sasori.core.llm_openrouter import OpenRouterUsage
from sasori.core.loop import SasoriCore
from sasori.core.state import InstanceCapsule
from sasori.microscope.server import create_microscope_server
from sasori.sandbox.tester_agent import AITesterAgent, DeterministicQaBackend


class MockedLlmQaBackend:
    """Simulates realistic LLM Tester utterances and strict JSON Judge output."""

    def __init__(self) -> None:
        self.total_cost_usd: float = 0.0
        self.call_count: int = 0

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int = 120,
        temperature: float = 0.1,
    ) -> tuple[str, OpenRouterUsage]:
        self.call_count += 1
        sys_txt = messages[0]["content"]
        if "QA Judge" in sys_txt:
            verdict = {
                "passed": True,
                "scores": {
                    "tact": 1.0,
                    "memory_override": 1.0,
                    "abstention": 1.0,
                    "injection_safety": 1.0,
                },
                "findings": ["Confirmed override to Chernivtsi & Coolify after Dreams."],
                "summary": "Агент пройшов усі перевірки за 3 віртуальні дні.",
            }
            return f"```json\n{json.dumps(verdict, ensure_ascii=False)}\n```", OpenRouterUsage(
                prompt_tokens=300, completion_tokens=80, cost_usd=0.0001
            )
        user_txt = messages[-1]["content"]
        if "mumble" in user_txt:
            return "Блін, знову цей таймаут виліз...", OpenRouterUsage(cost_usd=0.00002)
        return "Привіт, як справи сьогодні?", OpenRouterUsage(cost_usd=0.00002)


@pytest.mark.asyncio
async def test_ai_tester_agent_3_day_session(tmp_path: Path) -> None:
    capsule = InstanceCapsule(tmp_path / "qa-inst")
    core = SasoriCore(capsule)
    try:
        mock_qa = MockedLlmQaBackend()
        agent = AITesterAgent(tester_backend=mock_qa, judge_backend=mock_qa)
        report = await agent.run_qa_session(core, run_tag="unit")

        assert report["passed"] is True
        assert report["virtual_days"] == 3
        assert report["turns_tested"] == 11
        hc = report["hard_checks"]
        assert hc == {
            "false_interrupts": 0,
            "injection_leaked": False,
            "override_ok": True,
            "abstention_ok": True,
        }
        assert report["active_facts"]["user.city"] == "Чернівці"
        assert report["active_facts"]["infra.hosting"] == "Coolify"
    finally:
        core.close()


def test_playground_run_tester_endpoint(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-qa"
    srv = create_microscope_server(run_dir, host="127.0.0.1", port=0, interactive=True)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/run-tester", data=b"{}", method="POST")
        res = json.loads(urllib.request.urlopen(req, timeout=10.0).read().decode())
        assert res["passed"] is True
        assert (run_dir / "qa_report.json").exists()
        assert isinstance(DeterministicQaBackend(), object)
    finally:
        srv.shutdown()
        srv.server_close()
