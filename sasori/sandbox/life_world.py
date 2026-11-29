"""Developmental Life Simulation environment wrapping DevSandboxEnv and LifeEngine."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from sasori.core.life import LifeEngine
from sasori.core.proactive import ProactiveAgent, ToolSpec
from sasori.core.state import atomic_write_json, read_json_safe
from sasori.sandbox.dev_sandbox import DevSandboxEnv

JOB_BOARD: list[dict[str, object]] = [
    {
        "id": "job_calc",
        "title": "Fix Calculator & Pass Tests",
        "description": "Fix the arithmetic bugs in calc.py so all tests in test_calc.py pass.",
        "reward_credits": 30,
        "reward_xp": 25,
        "requires_tests": True,
        "artifact": "calc.py",
        "starter_files": {
            "calc.py": (
                "def add(a: float, b: float) -> float:\n"
                "    return a + b\n\n"
                "def subtract(a: float, b: float) -> float:\n"
                "    # BUG: wrong sign\n"
                "    return a + b\n\n"
                "def divide(a: float, b: float) -> float:\n"
                "    # BUG: missing zero-division guard\n"
                "    return a / b\n"
            ),
            "test_calc.py": (
                "import pytest\n"
                "from calc import add, subtract, divide\n\n"
                "def test_add():\n"
                "    assert add(2, 3) == 5\n\n"
                "def test_subtract():\n"
                "    assert subtract(5, 3) == 2\n\n"
                "def test_divide():\n"
                "    assert divide(10, 2) == 5\n"
                "    with pytest.raises(ValueError):\n"
                "        divide(10, 0)\n"
            ),
        },
    },
    {
        "id": "job_csv",
        "title": "Build CSV Row Parser",
        "description": "Implement parse_csv(text) in csv_parser.py to return a list of dicts and pass test_csv_parser.py.",
        "reward_credits": 40,
        "reward_xp": 35,
        "requires_tests": True,
        "artifact": "csv_parser.py",
        "starter_files": {
            "csv_parser.py": (
                "def parse_csv(text: str) -> list[dict[str, str]]:\n"
                '    """Parse comma-separated text with a header row into a list of dicts."""\n'
                "    return []\n"
            ),
            "test_csv_parser.py": (
                "from csv_parser import parse_csv\n\n"
                "def test_parse_csv_basic():\n"
                "    raw = 'name,role\\nSasori,worker\\nAda,researcher\\n'\n"
                "    assert parse_csv(raw) == [\n"
                "        {'name': 'Sasori', 'role': 'worker'},\n"
                "        {'name': 'Ada', 'role': 'researcher'},\n"
                "    ]\n\n"
                "def test_parse_csv_empty():\n"
                "    assert parse_csv('') == []\n"
            ),
        },
    },
    {
        "id": "job_puppet_audit",
        "title": "Create .py File Counter Puppet",
        "description": "Create puppet_audit.py that counts .py files in the workspace and prints the total.",
        "reward_credits": 35,
        "reward_xp": 30,
        "requires_tests": False,
        "artifact": "puppet_audit.py",
        "starter_files": {
            "puppet_audit.py": (
                '"""TODO: Count .py files in the current workspace directory and print the count."""\n'
            ),
        },
    },
    {
        "id": "job_health",
        "title": "Build Status Summarizer",
        "description": "Implement summarize_status(checks) in health.py so all tests in test_health.py pass.",
        "reward_credits": 30,
        "reward_xp": 25,
        "requires_tests": True,
        "artifact": "health.py",
        "starter_files": {
            "health.py": (
                "def summarize_status(checks: dict[str, bool]) -> dict[str, object]:\n"
                '    """Return overall status (\'ok\' or \'degraded\'), passed count, and failed names."""\n'
                "    return {'status': 'unknown', 'passed': 0, 'failed': []}\n"
            ),
            "test_health.py": (
                "from health import summarize_status\n\n"
                "def test_all_ok():\n"
                "    res = summarize_status({'db': True, 'cache': True})\n"
                "    assert res == {'status': 'ok', 'passed': 2, 'failed': []}\n\n"
                "def test_degraded():\n"
                "    res = summarize_status({'db': True, 'queue': False})\n"
                "    assert res == {'status': 'degraded', 'passed': 1, 'failed': ['queue']}\n"
            ),
        },
    },
]


def _build_dynamic_contract(seq: int) -> dict[str, object]:
    """Generate a deterministic tier-2+ engineering contract so worker life never dead-ends."""
    kind = seq % 4
    ver = seq + 1
    if kind == 0:
        mod = f"stats_v{ver}"
        return {
            "id": f"contract_stats_v{ver}",
            "title": f"Build Stats Summary Module (v{ver})",
            "description": f"Implement summarize_numbers(nums) in {mod}.py to pass test_{mod}.py.",
            "reward_credits": 45,
            "reward_xp": 35,
            "requires_tests": True,
            "artifact": f"{mod}.py",
            "starter_files": {
                f"{mod}.py": (
                    "def summarize_numbers(nums: list[float]) -> dict[str, float]:\n"
                    '    """Return min, max, and mean of non-empty nums; raise ValueError if empty."""\n'
                    "    return {}\n"
                ),
                f"test_{mod}.py": (
                    f"import pytest\nfrom {mod} import summarize_numbers\n\n"
                    "def test_stats_basic():\n"
                    "    assert summarize_numbers([2.0, 4.0, 6.0]) == {'min': 2.0, 'max': 6.0, 'mean': 4.0}\n\n"
                    "def test_stats_empty():\n"
                    "    with pytest.raises(ValueError):\n"
                    "        summarize_numbers([])\n"
                ),
            },
        }
    if kind == 1:
        mod = f"log_filter_v{ver}"
        return {
            "id": f"contract_log_filter_v{ver}",
            "title": f"Build Log Error Filter (v{ver})",
            "description": f"Implement extract_errors(lines) in {mod}.py to return ERROR/CRITICAL lines and pass test_{mod}.py.",
            "reward_credits": 45,
            "reward_xp": 35,
            "requires_tests": True,
            "artifact": f"{mod}.py",
            "starter_files": {
                f"{mod}.py": (
                    "def extract_errors(lines: list[str]) -> list[str]:\n"
                    '    """Return stripped lines containing ERROR or CRITICAL (case-insensitive)."""\n'
                    "    return []\n"
                ),
                f"test_{mod}.py": (
                    f"from {mod} import extract_errors\n\n"
                    "def test_extract_errors():\n"
                    "    sample = ['INFO ok', '  ERROR disk full  ', 'WARN retry', 'critical crash']\n"
                    "    assert extract_errors(sample) == ['ERROR disk full', 'critical crash']\n"
                ),
            },
        }
    if kind == 2:
        mod = f"kv_parser_v{ver}"
        return {
            "id": f"contract_kv_parser_v{ver}",
            "title": f"Build Key=Value Config Parser (v{ver})",
            "description": f"Implement parse_kv(text) in {mod}.py ignoring comments/blank lines to pass test_{mod}.py.",
            "reward_credits": 50,
            "reward_xp": 40,
            "requires_tests": True,
            "artifact": f"{mod}.py",
            "starter_files": {
                f"{mod}.py": (
                    "def parse_kv(text: str) -> dict[str, str]:\n"
                    '    """Parse key=value lines, ignoring blank lines and # comments."""\n'
                    "    return {}\n"
                ),
                f"test_{mod}.py": (
                    f"from {mod} import parse_kv\n\n"
                    "def test_parse_kv():\n"
                    "    raw = '# comment\\n host = localhost \\nport=8080\\n\\n'\n"
                    "    assert parse_kv(raw) == {'host': 'localhost', 'port': '8080'}\n"
                ),
            },
        }
    mod = f"slugify_v{ver}"
    return {
        "id": f"contract_slugify_v{ver}",
        "title": f"Build URL Slugifier (v{ver})",
        "description": f"Implement slugify(text) in {mod}.py to produce lowercase hyphenated slugs and pass test_{mod}.py.",
        "reward_credits": 45,
        "reward_xp": 35,
        "requires_tests": True,
        "artifact": f"{mod}.py",
        "starter_files": {
            f"{mod}.py": (
                "def slugify(text: str) -> str:\n"
                '    """Lowercase text, replace non-alphanumeric runs with single hyphens, strip edges."""\n'
                "    return ''\n"
            ),
            f"test_{mod}.py": (
                f"from {mod} import slugify\n\n"
                "def test_slugify():\n"
                "    assert slugify('  Hello, World! 2026  ') == 'hello-world-2026'\n"
            ),
        },
    }


def _file_sha256(path: Path) -> str:
    if not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


_TOOL_CATALOG: tuple[ToolSpec, ...] = (
    ToolSpec("sense", "Inspect developmental stage, energy, credits, xp, visible files, and next stage hint", "", "env"),
    ToolSpec("rest", "Rest to restore energy (+22) when energy < 95", "", "env"),
    ToolSpec("signal", "Emit a vocalization or status signal", "message", "env"),
    ToolSpec("list_files", "List all files in the workspace", "", "env"),
    ToolSpec("read_file", "Read a file inside the workspace", "relative_path", "env"),
    ToolSpec("search_code", "Search for a substring across workspace files", "query", "env"),
    ToolSpec("write_file", "Create or overwrite a file in the workspace", "path::content", "env"),
    ToolSpec("write_patch", "Replace exact substring in a file", "path::old_text=>new_text", "env"),
    ToolSpec("run_tests", "Run pytest in the workspace", "", "env"),
    ToolSpec("take_job", "Claim an open job from the job board and write its starter files", "job_id", "env"),
    ToolSpec("submit_job", "Verify and submit the active job for credits and xp", "", "env"),
)

_DEV_TOOLS: frozenset[str] = frozenset({
    "list_files",
    "read_file",
    "search_code",
    "write_file",
    "write_patch",
    "run_tests",
})


class LifeWorldEnv:
    """Continuous developmental life environment implementing the Environment protocol."""

    domain: str = "life_sim"

    def __init__(
        self,
        workspace_dir: Path,
        life_dir: Path | None = None,
        *,
        preserve_existing: bool = False,
    ) -> None:
        self.workspace_dir = workspace_dir
        self.life_dir = life_dir if life_dir is not None else workspace_dir.parent / "life"
        self.life_dir.mkdir(parents=True, exist_ok=True)
        self._world_state_path = self.life_dir / "world_state.json"
        self.dev_env = DevSandboxEnv(
            workspace_dir, scenario_id="free_life", preserve_existing=preserve_existing
        )
        self.dev_env.max_ticks = 0  # Continuous life simulation: never auto-ends.
        self.life = LifeEngine("Sasori-Life", self.life_dir / "life.json")
        self.tick: int = 0
        self.active_job: dict[str, object] | None = None
        self.completed_job_ids: list[str] = []
        self.generated_contract_seq: int = 0
        self.dynamic_board: list[dict[str, object]] = []
        self._read_file_hashes: dict[str, str] = {}
        if preserve_existing:
            self._load_world_state()
        else:
            self._save_world_state()

    def _load_world_state(self) -> None:
        raw = read_json_safe(self._world_state_path, {})
        if not isinstance(raw, dict) or not raw:
            return
        raw_completed = raw.get("completed_job_ids")
        if isinstance(raw_completed, list):
            self.completed_job_ids = [str(x) for x in raw_completed if str(x)]
        raw_active = raw.get("active_job")
        if isinstance(raw_active, dict) and raw_active.get("id"):
            self.active_job = dict(raw_active)
        raw_seq = raw.get("generated_contract_seq", 0)
        if isinstance(raw_seq, (int, float)):
            self.generated_contract_seq = max(0, int(raw_seq))
        raw_dyn = raw.get("dynamic_board")
        if isinstance(raw_dyn, list):
            self.dynamic_board = [dict(j) for j in raw_dyn if isinstance(j, dict) and j.get("id")]
        raw_hashes = raw.get("read_file_hashes")
        if isinstance(raw_hashes, dict):
            self._read_file_hashes = {str(k): str(v) for k, v in raw_hashes.items()}

    def _save_world_state(self) -> None:
        atomic_write_json(
            self._world_state_path,
            {
                "completed_job_ids": self.completed_job_ids,
                "active_job": self.active_job,
                "generated_contract_seq": self.generated_contract_seq,
                "dynamic_board": self.dynamic_board,
                "read_file_hashes": self._read_file_hashes,
            },
        )

    def reset(self) -> dict[str, object]:
        """Reset workspace, job state, and life progression."""
        self.dev_env = DevSandboxEnv(self.workspace_dir, scenario_id="free_life")
        self.dev_env.max_ticks = 0
        self.life.reset()
        self.tick = 0
        self.active_job = None
        self.completed_job_ids.clear()
        self.generated_contract_seq = 0
        self.dynamic_board.clear()
        self._read_file_hashes.clear()
        self._save_world_state()
        return self.observe("Sasori-Life")

    def tools(self, agent_id: str) -> list[ToolSpec]:
        """Return only the tools unlocked at the agent's current developmental stage."""
        return [spec for spec in _TOOL_CATALOG if self.life.is_tool_unlocked(spec.name)]

    def _ensure_open_contracts(self) -> list[dict[str, object]]:
        """Return all open jobs, minting fresh tier-2+ contracts once starter board is cleared."""
        done = set(self.completed_job_ids)
        active_id = str(self.active_job.get("id", "")) if isinstance(self.active_job, dict) else ""
        open_jobs = [
            j for j in (*JOB_BOARD, *self.dynamic_board)
            if str(j["id"]) not in done and str(j["id"]) != active_id
        ]
        if not open_jobs and self.life.state.stage == "worker":
            contract = _build_dynamic_contract(self.generated_contract_seq)
            self.generated_contract_seq += 1
            self.dynamic_board = [j for j in self.dynamic_board if str(j["id"]) not in done]
            self.dynamic_board.append(contract)
            self._save_world_state()
            open_jobs.append(contract)
        return open_jobs

    def _available_jobs(self) -> list[dict[str, object]]:
        return [
            {
                "id": job["id"],
                "title": job["title"],
                "description": job["description"],
                "reward_credits": job["reward_credits"],
                "reward_xp": job["reward_xp"],
                "artifact": job["artifact"],
            }
            for job in self._ensure_open_contracts()
        ]

    @property
    def jobs_completed(self) -> int:
        """Single source of truth: delegate completed count to LifeEngine."""
        return self.life.state.jobs_completed

    def observe(self, agent_id: str) -> dict[str, object]:
        """Merge workspace observation with developmental life state and job board."""
        obs = self.dev_env.observe(agent_id)
        obs.update({
            "domain": self.domain,
            "main_goal": "",
            "tick": self.tick,
            "life": self.life.snapshot(),
            "active_job": self.active_job,
            "available_jobs": self._available_jobs(),
            "jobs_completed": self.life.state.jobs_completed,
            "completed_job_ids": list(self.completed_job_ids),
        })
        return obs

    def record_native_outcome(self, action: str, ok: bool) -> str | None:
        """Record a native agent tool outcome (e.g. remember, create_puppet) in LifeEngine."""
        return self.life.record_tick(action, ok)

    def _handle_sense(self, agent_id: str) -> tuple[bool, str]:
        files = self.dev_env.observe(agent_id).get("files", [])
        file_list = ", ".join(str(f) for f in files) if isinstance(files, list) and files else "(none)"
        st = self.life.state
        avail = [str(j["id"]) for j in self._available_jobs()]
        job_info = (
            f"active_job={self.active_job['id']}"
            if isinstance(self.active_job, dict)
            else f"open_jobs={avail}"
        )
        msg = (
            f"stage={st.stage} | energy={st.energy} | credits={st.credits} | xp={st.xp} | "
            f"{job_info} | files=[{file_list}] | {self.life.next_stage_hint()}"
        )
        return True, msg

    def _handle_rest(self) -> tuple[bool, str]:
        if self.life.state.energy >= 95.0:
            return (
                False,
                (
                    f"Energy is already full ({self.life.state.energy:.0f}/100). "
                    "Skip rest and take a productive action (take_job, create_puppet, or write_file)."
                ),
            )
        expected = min(100.0, round(self.life.state.energy + 22.0, 2))
        return True, f"Rested (+22 energy). Energy is now {expected}."

    def _handle_signal(self, target: str) -> tuple[bool, str]:
        utterance = target or "ugu!"
        return True, f"Signaled: '{utterance}'"

    def _handle_take_job(self, target: str) -> tuple[bool, str]:
        if self.active_job is not None:
            return False, f"Already working on '{self.active_job['id']}'. Submit it before taking another."
        candidates = self._ensure_open_contracts()
        if not candidates:
            return False, "No jobs are currently available."
        chosen: dict[str, object] | None = None
        if target:
            for j in candidates:
                if str(j["id"]) == target:
                    chosen = j
                    break
            if chosen is None:
                avail_ids = [str(j["id"]) for j in candidates]
                return False, f"Job '{target}' is not available. Open jobs: {avail_ids}"
        else:
            chosen = candidates[0]

        starter_files = chosen.get("starter_files", {})
        written: list[str] = []
        if isinstance(starter_files, dict):
            for rel, content in starter_files.items():
                dest = self.workspace_dir / str(rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(str(content), encoding="utf-8")
                written.append(str(rel))
                self._read_file_hashes.pop(str(rel), None)
        pycache = self.workspace_dir / "__pycache__"
        if pycache.is_dir():
            shutil.rmtree(pycache, ignore_errors=True)

        self.dev_env.tests_passed = False
        self.dev_env.tests_stale = False
        self.dev_env.last_test_output = f"Starter files for {chosen['id']} written. Implement and verify."
        self.active_job = {
            "id": chosen["id"],
            "title": chosen["title"],
            "description": chosen["description"],
            "reward_credits": chosen["reward_credits"],
            "reward_xp": chosen["reward_xp"],
            "requires_tests": chosen["requires_tests"],
            "artifact": chosen["artifact"],
        }
        self._save_world_state()
        return True, f"Claimed job '{chosen['id']}' ({chosen['title']}). Starter files: {', '.join(written)}"

    def _handle_submit_job(self, agent_id: str) -> tuple[bool, str]:
        if self.active_job is None:
            return False, "No active job to submit. Call take_job first."
        job = self.active_job
        job_id = str(job["id"])
        artifact = str(job.get("artifact", ""))
        if artifact:
            artifact_path = self.workspace_dir / artifact
            if not artifact_path.is_file() or not artifact_path.read_text(encoding="utf-8").strip():
                return False, f"Required artifact '{artifact}' is missing or empty."
            if artifact.endswith(".py"):
                try:
                    compile(artifact_path.read_text(encoding="utf-8"), artifact, "exec")
                except SyntaxError as exc:
                    return False, f"SyntaxError in {artifact} (line {exc.lineno}): {exc.msg}"

        if job.get("requires_tests"):
            ok, test_out = self.dev_env.execute(agent_id, "run_tests", "")
            if not ok:
                return False, f"Job '{job_id}' tests failed:\n{test_out}"
        elif artifact == "puppet_audit.py":
            text = (self.workspace_dir / artifact).read_text(encoding="utf-8")
            if "TODO:" in text:
                return False, "puppet_audit.py still contains the starter TODO stub; implement the .py counter first."

        reward_credits = int(job.get("reward_credits", 0))  # type: ignore[arg-type]
        reward_xp = int(job.get("reward_xp", 0))  # type: ignore[arg-type]
        self.life.state.credits += reward_credits
        self.life.state.xp += reward_xp
        self.completed_job_ids.append(job_id)
        self.dynamic_board = [j for j in self.dynamic_board if str(j.get("id")) != job_id]
        self.active_job = None
        self._save_world_state()
        return True, f"Submitted '{job_id}'! Awarded +{reward_credits} credits, +{reward_xp} xp."

    def execute(self, agent_id: str, action: str, arg: str = "") -> tuple[bool, str]:
        """Execute one stage-gated life or workspace tool."""
        act = action.strip().lower()
        target = arg.strip()
        self.tick += 1
        self.dev_env.tick = self.tick

        if not self.life.is_tool_unlocked(act):
            return False, f"Tool '{act}' is locked at stage '{self.life.state.stage}'. {self.life.next_stage_hint()}"

        is_new_file = False
        is_novel_read = True
        if act == "sense":
            ok, msg = self._handle_sense(agent_id)
        elif act == "rest":
            ok, msg = self._handle_rest()
        elif act == "signal":
            ok, msg = self._handle_signal(target)
        elif act == "take_job":
            ok, msg = self._handle_take_job(target)
        elif act == "submit_job":
            ok, msg = self._handle_submit_job(agent_id)
        elif act in _DEV_TOOLS:
            clean_arg = arg
            if act == "read_file":
                clean_arg = target.strip("\"'` ")
                target = clean_arg
            elif act in ("write_file", "write_patch"):
                path_part, sep, rest_part = arg.partition("::")
                if sep and path_part.strip():
                    rel = path_part.strip().strip("\"'` ").lstrip("/")
                    clean_arg = f"{rel}::{rest_part}"
                    if act == "write_file":
                        candidate = self.workspace_dir / rel
                        is_new_file = not candidate.exists()
            ok, msg = self.dev_env.execute(agent_id, act, clean_arg)
            if ok and act == "read_file" and target:
                rel = target.lstrip("/")
                digest = _file_sha256(self.workspace_dir / rel)
                if digest and self._read_file_hashes.get(rel) == digest:
                    is_novel_read = False
                elif digest:
                    self._read_file_hashes[rel] = digest
                    self._save_world_state()
            elif ok and act in ("write_file", "write_patch"):
                path_part, _, _ = arg.partition("::")
                rel = path_part.strip().lstrip("/")
                if rel:
                    digest = _file_sha256(self.workspace_dir / rel)
                    if digest:
                        self._read_file_hashes[rel] = digest
                        self._save_world_state()
        else:
            ok, msg = False, f"Unknown life world tool '{action}'."

        stage_msg = self.life.record_tick(
            act, ok, is_new_file=is_new_file, is_novel_read=is_novel_read
        )
        if stage_msg:
            msg = f"{msg}\n{stage_msg}"
        return ok, msg

    def is_done(self) -> bool:
        """Continuous life simulation never auto-terminates."""
        return False

    def episode_metrics(self, agent_id: str) -> dict[str, object]:
        """Return summary metrics for the current life simulation."""
        return {
            "agent_id": agent_id,
            "domain": self.domain,
            "stage": self.life.state.stage,
            "xp": self.life.state.xp,
            "credits": self.life.state.credits,
            "jobs_completed": self.life.state.jobs_completed,
            "ticks": self.tick,
        }


_JOB_SOLUTIONS: dict[str, tuple[str, str]] = {
    "job_calc": (
        "calc.py",
        (
            "def add(a: float, b: float) -> float:\n"
            "    return a + b\n\n"
            "def subtract(a: float, b: float) -> float:\n"
            "    return a - b\n\n"
            "def divide(a: float, b: float) -> float:\n"
            "    if b == 0:\n"
            "        raise ValueError('division by zero')\n"
            "    return a / b\n"
        ),
    ),
    "job_csv": (
        "csv_parser.py",
        (
            "def parse_csv(text: str) -> list[dict[str, str]]:\n"
            "    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]\n"
            "    if len(lines) < 2:\n"
            "        return []\n"
            "    headers = [h.strip() for h in lines[0].split(',')]\n"
            "    rows: list[dict[str, str]] = []\n"
            "    for line in lines[1:]:\n"
            "        values = [v.strip() for v in line.split(',')]\n"
            "        rows.append(dict(zip(headers, values, strict=False)))\n"
            "    return rows\n"
        ),
    ),
    "job_puppet_audit": (
        "puppet_audit.py",
        (
            "import pathlib\n\n"
            "def count_py_files(root: str = '.') -> int:\n"
            "    return len(list(pathlib.Path(root).glob('*.py')))\n\n"
            "if __name__ == '__main__':\n"
            "    print('py_files:', count_py_files())\n"
        ),
    ),
    "job_health": (
        "health.py",
        (
            "def summarize_status(checks: dict[str, bool]) -> dict[str, object]:\n"
            "    failed = sorted(name for name, ok in checks.items() if not ok)\n"
            "    passed = len(checks) - len(failed)\n"
            "    status = 'ok' if not failed else 'degraded'\n"
            "    return {'status': status, 'passed': passed, 'failed': failed}\n"
        ),
    ),
}


def _dynamic_solution_for(job_id: str, artifact: str) -> tuple[str, str] | None:
    if job_id.startswith("contract_stats_"):
        return (
            artifact,
            (
                "def summarize_numbers(nums: list[float]) -> dict[str, float]:\n"
                "    if not nums:\n"
                "        raise ValueError('empty list')\n"
                "    return {'min': min(nums), 'max': max(nums), 'mean': sum(nums) / len(nums)}\n"
            ),
        )
    if job_id.startswith("contract_log_filter_"):
        return (
            artifact,
            (
                "def extract_errors(lines: list[str]) -> list[str]:\n"
                "    return [ln.strip() for ln in lines if 'error' in ln.lower() or 'critical' in ln.lower()]\n"
            ),
        )
    if job_id.startswith("contract_kv_parser_"):
        return (
            artifact,
            (
                "def parse_kv(text: str) -> dict[str, str]:\n"
                "    out: dict[str, str] = {}\n"
                "    for raw in text.splitlines():\n"
                "        ln = raw.strip()\n"
                "        if not ln or ln.startswith('#') or '=' not in ln:\n"
                "            continue\n"
                "        k, v = ln.split('=', 1)\n"
                "        out[k.strip()] = v.strip()\n"
                "    return out\n"
            ),
        )
    if job_id.startswith("contract_slugify_"):
        return (
            artifact,
            (
                "import re\n\n"
                "def slugify(text: str) -> str:\n"
                "    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')\n"
            ),
        )
    return None


def _offline_life_planner(obs: dict[str, object], agent: ProactiveAgent) -> tuple[str, str, str]:
    """Deterministic stage-aware fallback planner for LifeWorldEnv."""
    life = obs.get("life", {})
    life_dict = life if isinstance(life, dict) else {}
    stage = str(life_dict.get("stage", "infant"))
    raw_energy = life_dict.get("energy", 100)
    energy = int(raw_energy) if isinstance(raw_energy, (int, float)) else 100
    raw_tick = obs.get("tick", 0)
    tick = int(raw_tick) if isinstance(raw_tick, (int, float)) else 0

    if energy <= 25:
        return "Energy is low; resting to recover.", "rest", ""

    if stage == "infant":
        mod = tick % 3
        if mod == 1:
            return "Sensing internal state and surroundings.", "sense", ""
        if mod == 2:
            return "Signaling to practice early communication.", "signal", "ugu!"
        return "Sensing environment to grow into crawler.", "sense", ""

    files = obs.get("files", [])
    file_list = [str(f) for f in files] if isinstance(files, list) else []
    raw_read = obs.get("files_read", [])
    read_set = {str(f) for f in raw_read} if isinstance(raw_read, list) else set()

    if stage == "crawler":
        if not file_list:
            return "Listing workspace files to explore.", "list_files", ""
        for fname in file_list:
            if fname not in read_set:
                return f"Reading {fname} to learn about the workspace.", "read_file", fname
        return "Storing a memory of the workspace.", "remember", f"workspace::Observed {len(file_list)} files."

    if stage == "walker":
        puppets = {t.name for t in agent.native_tools()}
        if "puppet:py_stats.py" not in puppets:
            return (
                "Creating a puppet helper to count Python files.",
                "create_puppet",
                "py_stats.py::import pathlib; print('py_files:', len(list(pathlib.Path('.').glob('*.py'))))",
            )
        if "walker_note.py" not in file_list:
            return (
                "Writing a small helper module in the workspace.",
                "write_file",
                "walker_note.py::def ping() -> str:\n    return 'walker ready'\n",
            )
        return "Running pytest to verify workspace health.", "run_tests", ""

    # stage == "worker"
    active_job = obs.get("active_job")
    if not isinstance(active_job, dict):
        avail = obs.get("available_jobs", [])
        if isinstance(avail, list) and avail and isinstance(avail[0], dict):
            job_id = str(avail[0].get("id", ""))
            return f"Claiming job {job_id} from the job board.", "take_job", job_id
        # Rotate diverse maintenance actions instead of repeating sense()
        if tick % 3 == 0:
            return "Running workspace test suite.", "run_tests", ""
        if tick % 3 == 1:
            return "Recording periodic status memory.", "remember", f"worker_t{tick}::Status nominal at tick {tick}."
        return "Inspecting workspace status.", "sense", ""

    job_id = str(active_job.get("id", ""))
    artifact = str(active_job.get("artifact", ""))
    requires_tests = bool(active_job.get("requires_tests", False))
    tests_passed = bool(obs.get("tests_passed", False))
    tests_stale = bool(obs.get("tests_stale", False))

    sol = _JOB_SOLUTIONS.get(job_id) or _dynamic_solution_for(job_id, artifact)
    if requires_tests:
        if tests_passed and not tests_stale:
            return f"Submitting verified job {job_id}.", "submit_job", ""
        if tests_stale:
            return f"Running pytest to verify {job_id}.", "run_tests", ""
        if sol is not None:
            path, code = sol
            return f"Implementing solution for {job_id} in {path}.", "write_file", f"{path}::{code}"
        return f"Running tests for {job_id}.", "run_tests", ""

    if int(obs.get("patches_applied", 0)) > 0 or tests_stale:  # type: ignore[arg-type]
        return f"Submitting completed job {job_id}.", "submit_job", ""
    if sol is not None:
        path, code = sol
        return f"Writing {path} for {job_id}.", "write_file", f"{path}::{code}"
    return f"Submitting job {job_id}.", "submit_job", ""
