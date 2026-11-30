"""Tests for production-grade typed tool schemas, O(1) tool binding, run_script, and fast/slow models."""

from __future__ import annotations

import asyncio
from pathlib import Path

from sasori.core.proactive import ProactiveAgent
from sasori.runtime.graph import (
    LangGraphAgentRunner,
    _execute_skill,
    _serialize_tool_args,
    _StepContext,
)
from sasori.sandbox.digital_habitat import DigitalHabitatEnv
from sasori.skills.shell import SHELL_TOOL


def test_typed_tool_arg_serialization_handles_colons_and_arrows() -> None:
    # Code containing :: (Python slices) and => must serialize cleanly via typed fields
    code = "def rev(xs):\n    return xs[::-1]\n"
    assert _serialize_tool_args("write_file", {"path": "util.py", "content": code}) == f"util.py::{code}"
    assert (
        _serialize_tool_args("write_patch", {"path": "a.py", "old_text": "x=1", "new_text": "x=2"})
        == "a.py::x=1=>x=2"
    )
    assert _serialize_tool_args("run_script", {"path": "tools/check.py", "args": "--verbose"}) == "tools/check.py::--verbose"
    assert _serialize_tool_args("read_file", {"path": "notes.py"}) == "notes.py"
    # Legacy fallback still works
    assert _serialize_tool_args("read_file", {"arg": "notes.py"}) == "notes.py"
    # run_tests carries an optional target — one source of truth (the schema).
    assert _serialize_tool_args("run_tests", {"target": "sasori/tests/test_core.py"}) == "sasori/tests/test_core.py"
    assert _serialize_tool_args("run_tests", {"target": ""}) == ""


def test_run_tests_schema_accepts_target() -> None:
    """The run_tests typed schema exposes target; the LLM sees it, not a bare arg string."""
    from sasori.runtime.graph import _TYPED_TOOL_SCHEMAS

    schema = _TYPED_TOOL_SCHEMAS["run_tests"]
    assert "target" in schema.model_fields
    assert schema.model_fields["target"].default == ""


def test_volition_decision_is_a_structured_state() -> None:
    """The will is a structured state with a validated resolve, not a tool arg."""
    from pydantic import ValidationError

    from sasori.runtime.graph import _VolitionDecision

    d = _VolitionDecision(
        thought="t", say="s", self_goal="g",
        will={"mode": "BUILD", "commitment": "c", "rationale": "r", "resolve": 0.7},
    )
    assert d.will.mode == "BUILD"
    assert d.will.resolve == 0.7

    # resolve outside [0.2, 0.95] is rejected.
    try:
        _VolitionDecision(will={"mode": "BUILD", "commitment": "c", "resolve": 2.0})
    except ValidationError:
        pass
    else:
        raise AssertionError("resolve out of range must be rejected")


def test_internal_acts_vs_coordination_tools_are_disjoint(tmp_path: Path) -> None:
    """Internal acts (self) and coordination tools (other agents) are separate sets."""
    agent = ProactiveAgent("o1-agent", tmp_path / "cap")
    internal = {t.name for t in agent.internal_acts()}
    coordination = {t.name for t in agent.coordination_tools()}

    assert {"set_will", "recall", "remember", "create_puppet"} <= internal
    assert {"shared_write", "shared_read"} == coordination
    assert internal.isdisjoint(coordination)
    # Back-compat: native_tools still exposes the union in one list.
    assert internal <= {t.name for t in agent.native_tools()}
    assert coordination <= {t.name for t in agent.native_tools()}
    agent.close()


def test_execute_skill_runs_typed_args_without_string_roundtrip() -> None:
    """Skills execute through their Pydantic params, never a `::`-joined string."""
    ok, result = _execute_skill(SHELL_TOOL, {"command": "echo hi"})
    assert ok is True
    assert "hi" in result

    # Bad args fail validation instead of corrupting a string.
    ok, result = _execute_skill(SHELL_TOOL, {"command": 123})
    assert ok is False
    assert "invalid shell args" in result

    # Gemini sometimes emits the legacy {"arg": ...} shape; a lone arg maps to command.
    ok, result = _execute_skill(SHELL_TOOL, {"arg": "echo hi"})
    assert ok is True
    assert "hi" in result


def test_habitat_tool_binding_is_o1_without_puppet_bloat(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    env = DigitalHabitatEnv(ws, habitat_dir=tmp_path / "hab")
    agent = ProactiveAgent("o1-agent", tmp_path / "cap")
    # Even if 10 legacy puppets exist in capsule, Habitat does NOT bind them into LLM context
    for i in range(10):
        (agent.capsule.puppets_dir / f"junk_{i}.py").write_text("print('hi')\n", encoding="utf-8")

    runner = LangGraphAgentRunner(checkpoint_db=tmp_path / "cp.sqlite")
    ctx = _StepContext(agent=agent, env=env, fallback_planner=lambda o, a: ("", "inspect_habitat", ""), trace_id="t1")
    lc_tools = asyncio.run(runner._build_lc_tools(ctx))
    names = {t.name for t in lc_tools}

    assert "run_script" in names
    assert "set_will" not in names  # the will is a structured state, not a tool
    assert "create_puppet" not in names
    assert not any(n.startswith("puppet") for n in names)
    assert "delegate" in names
    assert "shared_write" in names
    assert "shared_read" in names
    # External skills are bound; shell is the agent's primary hand.
    assert "shell" in names
    assert len(lc_tools) <= 19
    # Legacy env tools are shell-covered: the LLM no longer sees them.
    assert not {"list_files", "search_code", "write_patch", "run_tests"} & names
    # The guard resolves allowed tools from ctx.skill_map, not just all_tools():
    # skills must be present there too, or the guard blocks them.
    assert "shell" in ctx.skill_map
    agent.close()


def test_habitat_run_script_executes_and_blocks_path_escape(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    env = DigitalHabitatEnv(ws, habitat_dir=tmp_path / "hab")
    ok_w, _ = env.execute(
        "Sasori-Habitat",
        "write_file",
        "tools/echo_args.py::import sys\nprint('ARGS:', ' '.join(sys.argv[1:]))\n",
    )
    assert ok_w is True

    ok_run, out = env.execute("Sasori-Habitat", "run_script", "tools/echo_args.py::hello world")
    assert ok_run is True
    assert "ARGS: hello world" in out

    ok_esc, msg_esc = env.execute("Sasori-Habitat", "run_script", "../outside.py::")
    assert ok_esc is False
    assert "escapes" in msg_esc.lower()


def test_fast_and_slow_lanes_use_distinct_models(tmp_path: Path) -> None:
    runner = LangGraphAgentRunner(checkpoint_db=tmp_path / "cp.sqlite")
    fast_llm = runner._get_llm("sk-test", "normal", lane="fast")
    slow_llm = runner._get_llm("sk-test", "normal", lane="slow")
    assert fast_llm.model_name == runner.fast_model
    assert slow_llm.model_name == runner.slow_model
    assert runner.fast_model != runner.slow_model
