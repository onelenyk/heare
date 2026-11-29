"""Sandboxed Dev/Repo Environment where ProactiveAgent works with real files, pytest, and puppet synthesis."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from sasori.core.llm_openrouter import OpenRouterClient
from sasori.core.proactive import Playbook, ProactiveAgent, ToolSpec


def _match_patch_snippet(
    content: str, old_part: str, new_part: str
) -> tuple[str | None, str]:
    """Find the exact `old_part` in `content`, tolerating whitespace/indent drift.

    Returns (old_clean, new_clean) where old_clean is the real text to replace,
    or (None, "") when no match can be found.
    """
    new_clean = new_part.strip("\n")

    # 1. Exact match (newlines trimmed).
    old_clean = old_part.strip("\n")
    if old_clean and old_clean in content:
        return old_clean, new_clean

    # 2. Fully stripped block (leading/trailing whitespace on the whole arg).
    old_trimmed = old_part.strip()
    if old_trimmed and old_trimmed in content:
        return old_trimmed, new_part.strip()

    # 3. Line-normalized match: the model often reconstructs indentation
    #    from memory; compare lines with leading whitespace stripped.
    lines = content.splitlines()
    norm_lines = [line.strip() for line in lines]
    old_norm_lines = [line.strip() for line in old_part.splitlines()]

    for i in range(len(norm_lines) - len(old_norm_lines) + 1):
        window = norm_lines[i : i + len(old_norm_lines)]
        if window == old_norm_lines:
            return "\n".join(lines[i : i + len(old_norm_lines)]), new_clean

    return None, ""


SCENARIOS: dict[str, dict[str, object]] = {
    "discount_bug": {
        "title_en": "Pricing Discount & Tax Bug",
        "title_uk": "Баг у розрахунку знижки й податку",
        "goal": "Investigate why pytest fails in the sandbox project, patch the bug, and verify all tests pass.",
        "files": {
            "pricing.py": (
                "def final_price(amount: float, discount_pct: float = 0.0, tax_pct: float = 10.0) -> float:\n"
                '    """Compute final price after discount and tax."""\n'
                "    if amount < 0:\n"
                "        raise ValueError('amount must be non-negative')\n"
                "    # BUG: adds discount instead of subtracting it!\n"
                "    discounted = amount * (1.0 + discount_pct / 100.0)\n"
                "    return round(discounted * (1.0 + tax_pct / 100.0), 2)\n"
            ),
            "test_pricing.py": (
                "from pricing import final_price\n\n"
                "def test_no_discount():\n"
                "    assert final_price(100.0, 0.0, 10.0) == 110.0\n\n"
                "def test_with_discount():\n"
                "    assert final_price(100.0, 20.0, 10.0) == 88.0\n"
            ),
        },
    },
    "rate_limiter": {
        "title_en": "Off-by-One Rate Limiter",
        "title_uk": "Помилка на одиницю в Rate Limiter",
        "goal": "Find and fix the off-by-one bug in limiter.py so all pytest checks pass.",
        "files": {
            "limiter.py": (
                "class RateLimiter:\n"
                "    def __init__(self, max_calls: int) -> None:\n"
                "        self.max_calls = max_calls\n"
                "        self.calls = 0\n\n"
                "    def allow(self) -> bool:\n"
                "        # BUG: allows one extra call because of <= instead of <\n"
                "        if self.calls <= self.max_calls:\n"
                "            self.calls += 1\n"
                "            return True\n"
                "        return False\n"
            ),
            "test_limiter.py": (
                "from limiter import RateLimiter\n\n"
                "def test_limiter_enforces_exact_cap():\n"
                "    lim = RateLimiter(2)\n"
                "    assert lim.allow() is True\n"
                "    assert lim.allow() is True\n"
                "    assert lim.allow() is False\n"
            ),
        },
    },
    "free_audit": {
        "title_en": "Free Life: Repo Audit & Tool Synthesis",
        "title_uk": "Free Life: Аудит коду і створення інструменту",
        "goal": "Free Life — no fixed command. Inspect the sandbox codebase, synthesize a helper puppet tool if useful, and fix any hidden issue you discover.",
        "files": {
            "parser.py": (
                "def parse_kv_lines(text: str) -> dict[str, str]:\n"
                "    out: dict[str, str] = {}\n"
                "    for line in text.splitlines():\n"
                "        if '=' not in line:\n"
                "            continue\n"
                "        k, v = line.split('=', 1)\n"
                "        # BUG: strips key but forgets to strip value or skip # comments\n"
                "        out[k.strip()] = v\n"
                "    return out\n"
            ),
            "test_parser.py": (
                "from parser import parse_kv_lines\n\n"
                "def test_parse_trims_values_and_skips_comments():\n"
                "    raw = '# comment=ignored\\n host = 127.0.0.1 \\n'\n"
                "    assert parse_kv_lines(raw) == {'host': '127.0.0.1'}\n"
            ),
        },
    },
    "free_life": {
        "title_en": "Free Life (No Goal)",
        "title_uk": "Вільне життя (Без мети)",
        "goal": "",
        "max_ticks": 120,
        "files": {
            "notes.py": (
                '"""A small living workspace with no fixed task."""\n\n'
                "def summarize_text(text: str) -> dict[str, int]:\n"
                "    lines = [ln for ln in text.splitlines() if ln.strip()]\n"
                "    words = text.split()\n"
                "    return {'lines': len(lines), 'words': len(words)}\n"
            ),
            "test_notes.py": (
                "from notes import summarize_text\n\n"
                "def test_summarize_text():\n"
                "    assert summarize_text('hello world\\n') == {'lines': 1, 'words': 2}\n"
            ),
        },
    },
}


class DevSandboxEnv:
    """Isolated code & test workspace implementing the Environment protocol."""

    domain: str = "dev_sandbox"

    def __init__(
        self,
        workspace_dir: Path,
        *,
        scenario_id: str = "discount_bug",
        preserve_existing: bool = False,
    ) -> None:
        self.workspace_dir = workspace_dir
        self.scenario_id = scenario_id if scenario_id in SCENARIOS else "discount_bug"
        self.tick: int = 0
        raw_max = SCENARIOS[self.scenario_id].get("max_ticks", 20)
        self.max_ticks: int = int(raw_max) if isinstance(raw_max, int) else 20
        self.tests_passed: bool = False
        self.tests_stale: bool = True
        self.last_test_output: str = "Tests not run yet."
        self.last_event: str = "Sandbox initialized."
        self.files_read: set[str] = set()
        self.patches_applied: int = 0
        self.failed_actions: int = 0
        self.main_goal: str = str(SCENARIOS[self.scenario_id]["goal"])
        if not (preserve_existing and self.workspace_dir.is_dir() and any(self.workspace_dir.iterdir())):
            self._reset_files()

    def _reset_files(self) -> None:
        if self.workspace_dir.exists():
            shutil.rmtree(self.workspace_dir)
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        files = SCENARIOS[self.scenario_id]["files"]
        assert isinstance(files, dict)
        for rel, content in files.items():
            (self.workspace_dir / str(rel)).write_text(str(content), encoding="utf-8")

    def _safe_path(self, rel: str) -> Path | None:
        cleaned = rel.strip().lstrip("/")
        if not cleaned:
            return None
        root = self.workspace_dir.resolve()
        candidate = (root / cleaned).resolve()
        if candidate != root and root not in candidate.parents:
            return None
        return candidate

    # --- Environment protocol ---

    def tools(self, agent_id: str) -> list[ToolSpec]:
        return [
            ToolSpec("list_files", "List all files in the sandbox workspace", "", "env"),
            ToolSpec("read_file", "Read a file inside the sandbox", "relative_path", "env"),
            ToolSpec("search_code", "Search for a substring across sandbox files", "query", "env"),
            ToolSpec("write_patch", "Replace exact substring in a file", "path::old_text=>new_text", "env"),
            ToolSpec("write_file", "Create or overwrite a file in the sandbox", "path::content", "env"),
            ToolSpec(
                "run_tests",
                "Run pytest in the sandbox workspace; pass a relative test file or path to run only that target (faster than the whole suite)",
                "optional_test_file",
                "env",
            ),
        ]

    def _visible_files(self) -> list[str]:
        return sorted(
            str(p.relative_to(self.workspace_dir))
            for p in self.workspace_dir.rglob("*")
            if p.is_file() and not any(part.startswith(".") or part == "__pycache__" for part in p.parts)
        )

    def observe(self, agent_id: str) -> dict[str, object]:
        files = self._visible_files()
        return {
            "domain": self.domain,
            "scenario": self.scenario_id,
            "main_goal": self.main_goal,
            "tick": self.tick,
            "ticks_left": max(0, self.max_ticks - self.tick),
            "files": files,
            "files_read": sorted(self.files_read),
            "patches_applied": self.patches_applied,
            "tests_passed": self.tests_passed,
            "tests_stale": self.tests_stale,
            "last_test_output": self.last_test_output[-500:],
            "last_event": self.last_event,
        }

    def execute(self, agent_id: str, action: str, arg: str = "") -> tuple[bool, str]:
        act = action.strip().lower()
        target = arg.strip()

        if act == "list_files":
            files = self._visible_files()
            self.last_event = f"Listed files: {', '.join(files)}"
            return True, self.last_event

        if act == "read_file":
            p = self._safe_path(target)
            if p is None or not p.is_file():
                self.failed_actions += 1
                return False, f"File '{target}' not found in sandbox."
            self.files_read.add(target)
            content = p.read_text(encoding="utf-8")
            self.last_event = f"Read {target} ({len(content)} chars)."
            return True, f"--- {target} ---\n{content}"

        if act == "search_code":
            q = target.lower()
            if not q:
                return False, "Provide a search query."
            hits: list[str] = []
            for p in sorted(self.workspace_dir.rglob("*.py")):
                if "__pycache__" in p.parts:
                    continue
                for idx, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                    if q in line.lower():
                        hits.append(f"{p.name}:{idx}: {line.strip()}")
            self.last_event = f"Search '{target}' -> {len(hits)} matches."
            return True, "\n".join(hits[:12]) or "No matches."

        if act == "write_patch":
            path_part, sep1, rest = arg.partition("::")
            old_part, sep2, new_part = rest.partition("=>")
            if not sep1 or not sep2:
                self.failed_actions += 1
                return False, "Usage: path::old_text=>new_text"
            p = self._safe_path(path_part)
            if p is None or not p.is_file():
                self.failed_actions += 1
                return False, f"File '{path_part.strip()}' not found."
            content = p.read_text(encoding="utf-8")
            old_clean, new_clean = _match_patch_snippet(content, old_part, new_part)
            if old_clean is None:
                self.failed_actions += 1
                return (
                    False,
                    f"Target snippet not found in {path_part.strip()}. Current file content:\n"
                    f"--- {path_part.strip()} ---\n{content[:1500]}\n---\n"
                    "Retry write_patch with an exact snippet copied from the file above.",
                )
            updated = content.replace(old_clean, new_clean, 1)
            p.write_text(updated, encoding="utf-8")
            pycache = p.parent / "__pycache__"
            if pycache.is_dir():
                shutil.rmtree(pycache, ignore_errors=True)
            self.patches_applied += 1
            self.tests_passed = False
            self.tests_stale = True
            self.last_test_output = "Code was patched — previous test output is stale. Run run_tests() to verify!"
            self.last_event = f"Patched {path_part.strip()}."
            return True, self.last_event

        if act == "write_file":
            path_part, sep, content = arg.partition("::")
            if not sep or not path_part.strip():
                self.failed_actions += 1
                return False, "Usage: path::content"
            p = self._safe_path(path_part)
            if p is None:
                self.failed_actions += 1
                return False, f"Invalid path '{path_part.strip()}'."
            if path_part.strip().endswith(".py"):
                try:
                    compile(content, path_part.strip(), "exec")
                except SyntaxError as exc:
                    self.failed_actions += 1
                    return (
                        False,
                        f"SyntaxError in {path_part.strip()} (line {exc.lineno}): {exc.msg}. Fix and retry write_file.",
                    )
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            pycache = p.parent / "__pycache__"
            if pycache.is_dir():
                shutil.rmtree(pycache, ignore_errors=True)
            self.patches_applied += 1
            self.tests_passed = False
            self.tests_stale = True
            self.last_test_output = "Workspace changed — run run_tests() to verify."
            self.last_event = f"Wrote {path_part.strip()} ({len(content)} chars)."
            return True, self.last_event

        if act == "run_tests":
            cmd = [
                sys.executable,
                "-B",
                "-m",
                "pytest",
                "-q",
                "-W",
                "ignore::DeprecationWarning",
                "--tb=short",
                "--maxfail=3",
            ]
            if target:
                safe = self._safe_path(target)
                if safe is None:
                    self.failed_actions += 1
                    return False, f"Invalid test target '{target}'."
                cmd.append(str(safe))
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(self.workspace_dir),
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                out = (proc.stdout + "\n" + proc.stderr).strip()
                self.last_test_output = out[-1800:]
                self.tests_passed = proc.returncode == 0
                self.tests_stale = False
                self.last_event = (
                    "All pytest checks PASSED!"
                    if self.tests_passed
                    else f"pytest FAILED (exit={proc.returncode})."
                )
                return self.tests_passed, self.last_test_output
            except (OSError, subprocess.SubprocessError) as exc:
                self.failed_actions += 1
                return False, f"Failed to run pytest: {exc}"

        self.failed_actions += 1
        return False, f"Unknown sandbox tool '{action}'."

    def is_done(self) -> bool:
        if self.max_ticks <= 0:
            return False
        if self.scenario_id == "free_life":
            return self.tick >= self.max_ticks
        return self.tests_passed or self.tick >= self.max_ticks

    def episode_metrics(self, agent_id: str) -> dict[str, object]:
        score = (100.0 if self.tests_passed else 20.0) - self.tick * 2.5 - self.failed_actions * 4.0
        return {
            "agent_id": agent_id,
            "scenario": self.scenario_id,
            "won": self.tests_passed,
            "ticks": self.tick,
            "patches": self.patches_applied,
            "failed_actions": self.failed_actions,
            "score": round(score, 2),
        }


def _offline_dev_planner(obs: dict[str, object], agent: ProactiveAgent) -> tuple[str, str, str]:
    """Deterministic fallback planner demonstrating observe -> read -> patch -> verify."""
    sc = str(obs.get("scenario", ""))
    files = obs.get("files", [])
    read_set = set(obs.get("files_read", []))  # type: ignore[arg-type]
    tick = int(obs.get("tick", 0))  # type: ignore[arg-type]

    if sc == "free_life":
        if isinstance(files, list):
            for f in files:
                if str(f) not in read_set:
                    return f"Reading {f} to understand the workspace.", "read_file", str(f)
        puppets = {t.name for t in agent.native_tools()}
        if "puppet:py_stats.py" not in puppets:
            return (
                "Synthesizing a reusable puppet helper to count Python lines.",
                "create_puppet",
                "py_stats.py::import pathlib; print('py_files:', len(list(pathlib.Path('.').glob('*.py'))))",
            )
        return "Exploring workspace files at my own pace.", "list_files", ""

    if obs.get("tests_passed"):
        return "All tests pass!", "run_tests", ""

    if tick <= 1 and "Last" not in str(obs.get("last_test_output", "")):
        return "Running pytest first to see exact failure.", "run_tests", ""

    if isinstance(files, list):
        for f in files:
            if str(f) not in read_set:
                return f"Reading {f} before patching.", "read_file", str(f)

    if int(obs.get("patches_applied", 0)) > 0 and not obs.get("tests_passed"):  # type: ignore[arg-type]
        return "Verifying patched code with pytest.", "run_tests", ""

    # Create a helper puppet once as self-improvement demo
    puppets = {t.name for t in agent.native_tools()}
    if "puppet:py_stats.py" not in puppets and tick <= 5:
        return (
            "Synthesizing a reusable puppet helper to count Python lines.",
            "create_puppet",
            "py_stats.py::import pathlib, sys; print('py_files:', len(list(pathlib.Path('.').glob('*.py'))))",
        )

    sc = str(obs.get("scenario", ""))
    if sc == "discount_bug":
        return (
            "Fixing discount sign bug in pricing.py.",
            "write_patch",
            "pricing.py::discounted = amount * (1.0 + discount_pct / 100.0)=>discounted = amount * (1.0 - discount_pct / 100.0)",
        )
    if sc == "rate_limiter":
        return (
            "Fixing off-by-one comparison in limiter.py.",
            "write_patch",
            "limiter.py::if self.calls <= self.max_calls:=>if self.calls < self.max_calls:",
        )
    if sc == "free_life":
        return "Exploring the workspace at my own pace.", "list_files", ""
    return (
        "Fixing value strip and comment skip in parser.py.",
        "write_patch",
        "parser.py::for line in text.splitlines():\n        if '=' not in line:\n            continue\n        k, v = line.split('=', 1)\n        # BUG: strips key but forgets to strip value or skip # comments\n        out[k.strip()] = v=>for line in text.splitlines():\n        s = line.strip()\n        if not s or s.startswith('#') or '=' not in s:\n            continue\n        k, v = s.split('=', 1)\n        out[k.strip()] = v.strip()",
    )


DEFAULT_PERSONAL_GOAL = "Fix bugs cleanly, verify with pytest, and build reusable puppets."


class DevSandboxRunner:
    """Runs ProactiveAgent inside DevSandboxEnv and shares universal Playbook rules."""

    def __init__(
        self,
        sandbox_root: Path,
        *,
        use_openrouter: bool = True,
        scenario_id: str = "discount_bug",
    ) -> None:
        self.sandbox_root = sandbox_root
        self.client: OpenRouterClient | None = None
        if use_openrouter and os.environ.get("OPENROUTER_API_KEY", "").strip():
            self.client = OpenRouterClient()
        self.env = DevSandboxEnv(sandbox_root / "workspace", scenario_id=scenario_id)
        self.agent = ProactiveAgent(
            "Sasori-Dev",
            sandbox_root / "agent",
            persona="pragmatic",
            personal_goal="" if self.env.scenario_id == "free_life" else DEFAULT_PERSONAL_GOAL,
            client=self.client,
        )
        self.history: list[dict[str, object]] = []
        self.reflected: bool = False

    def close(self) -> None:
        self.agent.close()

    def import_universal_playbook(self, world_dir: Path) -> int:
        """Transfer universal rules learned in Mini-World into the Dev agent's Playbook."""
        imported = 0
        sessions_dir = world_dir / "sessions"
        if not sessions_dir.is_dir():
            return 0
        for pb_file in sessions_dir.glob("*/agents/*/playbook.json"):
            pb = Playbook(pb_file)
            for rule in pb.rules:
                if rule.scope == "universal" and rule.confidence >= 0.6:
                    self.agent.playbook.add_or_reinforce(
                        rule.rule,
                        scope="universal",
                        confidence=rule.confidence,
                        source="transfer",
                    )
                    imported += 1
        return imported

    def reset(self, *, scenario_id: str | None = None) -> dict[str, object]:
        sc = scenario_id or self.env.scenario_id
        self.env = DevSandboxEnv(self.sandbox_root / "workspace", scenario_id=sc)
        self.history.clear()
        self.reflected = False
        self.agent.recent_actions.clear()
        self.agent.recent_says.clear()
        self.agent.last_tool_result = ""
        self.agent.failed_actions = 0
        self.agent.personal_goal = "" if self.env.scenario_id == "free_life" else DEFAULT_PERSONAL_GOAL
        if self.env.scenario_id == "free_life":
            self.agent.self_goal = ""
        return self.snapshot()

    async def step(self) -> dict[str, object]:
        if self.env.is_done():
            if not self.reflected:
                self.reflected = True
                self.agent.reflect_episode(self.env)
            return {"tick": self.env.tick, "done": True}

        self.env.tick += 1
        res = await self.agent.step(self.env, fallback_planner=_offline_dev_planner)
        self.history.append({"tick": self.env.tick, **res})
        self.history = self.history[-30:]

        if self.env.is_done() and not self.reflected:
            self.reflected = True
            self.agent.reflect_episode(self.env)

        return {"tick": self.env.tick, **res, "done": self.env.is_done()}

    def snapshot(self) -> dict[str, object]:
        files_content: dict[str, str] = {}
        for p in sorted(self.env.workspace_dir.rglob("*.py")):
            if "__pycache__" not in p.parts:
                files_content[str(p.relative_to(self.env.workspace_dir))] = p.read_text(encoding="utf-8")
        puppets = [t.name for t in self.agent.native_tools() if t.source == "puppet"]
        return {
            "scenario_id": self.env.scenario_id,
            "scenarios": [
                {"id": k, "title_en": v["title_en"], "title_uk": v["title_uk"]}
                for k, v in SCENARIOS.items()
            ],
            "main_goal": self.env.main_goal,
            "self_goal": self.agent.self_goal,
            "tick": self.env.tick,
            "max_ticks": self.env.max_ticks,
            "tests_passed": self.env.tests_passed,
            "done": self.env.is_done(),
            "last_test_output": self.env.last_test_output,
            "last_event": self.env.last_event,
            "files": files_content,
            "puppets": puppets,
            "playbook": self.agent.playbook.to_list()[:10],
            "self_config": self.agent.self_config.to_dict(),
            "history": self.history[-12:],
            "llm_enabled": self.client is not None,
        }
