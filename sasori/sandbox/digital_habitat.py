"""Open Digital Habitat environment: no infant/XP/credits — pure digital lab with challenges & journal."""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from sasori.core.proactive import ProactiveAgent, ToolSpec
from sasori.core.state import atomic_write_json, read_json_safe
from sasori.sandbox.dev_sandbox import DevSandboxEnv

CHALLENGE_POOL: list[dict[str, object]] = [
    {
        "id": "ch_expr_eval",
        "tier": 1,
        "family": "parsing_and_logic",
        "title": "Safe Arithmetic Expression Evaluator",
        "description": (
            "Implement evaluate(expr: str) -> float in expr_eval.py supporting +, -, *, /, "
            "parentheses, and floats WITHOUT using eval()/exec(), and pass test_expr_eval.py."
        ),
        "artifact": "expr_eval.py",
        "starter_files": {
            "expr_eval.py": (
                "def evaluate(expr: str) -> float:\n"
                '    """Safely evaluate arithmetic expression (+, -, *, /, parentheses) without eval()."""\n'
                "    raise NotImplementedError\n"
            ),
            "test_expr_eval.py": (
                "import pytest\n"
                "from expr_eval import evaluate\n\n"
                "def test_basic_precedence():\n"
                "    assert evaluate('2 + 3 * 4') == 14.0\n"
                "    assert evaluate('(2 + 3) * 4') == 20.0\n\n"
                "def test_division_and_parens():\n"
                "    assert evaluate('10 / (2 + 3) - 1') == 1.0\n"
                "    with pytest.raises(ZeroDivisionError):\n"
                "        evaluate('5 / 0')\n"
            ),
        },
    },
    {
        "id": "ch_graph_bfs",
        "tier": 2,
        "family": "algorithms",
        "title": "Shortest Path Finder (Unweighted Graph)",
        "description": (
            "Implement shortest_path(graph, start, goal) in graph_paths.py returning the shortest "
            "node list or None if unreachable, and pass test_graph_paths.py."
        ),
        "artifact": "graph_paths.py",
        "starter_files": {
            "graph_paths.py": (
                "def shortest_path(graph: dict[str, list[str]], start: str, goal: str) -> list[str] | None:\n"
                '    """Return shortest path from start to goal using BFS, or None if unreachable."""\n'
                "    return None\n"
            ),
            "test_graph_paths.py": (
                "from graph_paths import shortest_path\n\n"
                "def test_shortest_path_found():\n"
                "    g = {'A': ['B', 'C'], 'B': ['D'], 'C': ['D', 'E'], 'D': ['E'], 'E': []}\n"
                "    assert shortest_path(g, 'A', 'E') == ['A', 'C', 'E']\n\n"
                "def test_shortest_path_unreachable():\n"
                "    g = {'A': ['B'], 'B': [], 'C': []}\n"
                "    assert shortest_path(g, 'A', 'C') is None\n"
            ),
        },
    },
    {
        "id": "ch_text_index",
        "tier": 2,
        "family": "information_retrieval",
        "title": "Inverted Full-Text Search Index",
        "description": (
            "Implement MiniIndex in text_index.py with add(doc_id, text) and search(query) -> list[str] "
            "(AND semantics, case-insensitive, sorted doc_ids) and pass test_text_index.py."
        ),
        "artifact": "text_index.py",
        "starter_files": {
            "text_index.py": (
                "class MiniIndex:\n"
                "    def __init__(self) -> None:\n"
                "        pass\n\n"
                "    def add(self, doc_id: str, text: str) -> None:\n"
                "        pass\n\n"
                "    def search(self, query: str) -> list[str]:\n"
                "        return []\n"
            ),
            "test_text_index.py": (
                "from text_index import MiniIndex\n\n"
                "def test_index_and_search():\n"
                "    idx = MiniIndex()\n"
                "    idx.add('d1', 'Digital Umwelt and Volition')\n"
                "    idx.add('d2', 'Volition drives autonomous exploration')\n"
                "    idx.add('d3', 'Pure Python habitat')\n"
                "    assert idx.search('volition') == ['d1', 'd2']\n"
                "    assert idx.search('volition umwelt') == ['d1']\n"
                "    assert idx.search('missing') == []\n"
            ),
        },
    },
    {
        "id": "ch_wal_store",
        "tier": 3,
        "family": "systems_persistence",
        "title": "Append-Only WAL Key-Value Store",
        "description": (
            "Implement WalKV(path) in wal_kv.py supporting set(k, v), delete(k), get(k), "
            "and crash-safe replay on reopen, passing test_wal_kv.py."
        ),
        "artifact": "wal_kv.py",
        "starter_files": {
            "wal_kv.py": (
                "from pathlib import Path\n\n"
                "class WalKV:\n"
                "    def __init__(self, path: Path) -> None:\n"
                "        self.path = Path(path)\n\n"
                "    def set(self, key: str, value: str) -> None:\n"
                "        pass\n\n"
                "    def delete(self, key: str) -> None:\n"
                "        pass\n\n"
                "    def get(self, key: str) -> str | None:\n"
                "        return None\n"
            ),
            "test_wal_kv.py": (
                "from pathlib import Path\n"
                "from wal_kv import WalKV\n\n"
                "def test_wal_persistence_and_delete(tmp_path: Path):\n"
                "    wal = tmp_path / 'store.wal'\n"
                "    db = WalKV(wal)\n"
                "    db.set('mode', 'EXPLORE')\n"
                "    db.set('temp', '123')\n"
                "    db.delete('temp')\n"
                "    reopened = WalKV(wal)\n"
                "    assert reopened.get('mode') == 'EXPLORE'\n"
                "    assert reopened.get('temp') is None\n"
            ),
        },
    },
    {
        "id": "ch_rate_limiter",
        "tier": 2,
        "family": "systems_control",
        "title": "Deterministic Token-Bucket Rate Limiter",
        "description": (
            "Implement TokenBucket(capacity, refill_rate) in token_bucket.py with allow(now, cost=1.0) -> bool "
            "using explicit timestamps (no sleep), passing test_token_bucket.py."
        ),
        "artifact": "token_bucket.py",
        "starter_files": {
            "token_bucket.py": (
                "class TokenBucket:\n"
                "    def __init__(self, capacity: float, refill_rate: float) -> None:\n"
                "        self.capacity = capacity\n"
                "        self.refill_rate = refill_rate\n\n"
                "    def allow(self, now: float, cost: float = 1.0) -> bool:\n"
                "        return False\n"
            ),
            "test_token_bucket.py": (
                "from token_bucket import TokenBucket\n\n"
                "def test_token_bucket_refill():\n"
                "    tb = TokenBucket(capacity=2.0, refill_rate=1.0)\n"
                "    assert tb.allow(now=0.0) is True\n"
                "    assert tb.allow(now=0.0) is True\n"
                "    assert tb.allow(now=0.0) is False\n"
                "    assert tb.allow(now=1.0) is True\n"
            ),
        },
    },
]


def _file_sha256(path: Path) -> str:
    if not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


_HABITAT_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "inspect_habitat",
        "Inspect workspace files, open challenges, active challenge, and recent journal notes",
        "",
        "env",
    ),
    ToolSpec("list_files", "List all files in the workspace", "", "env"),
    ToolSpec("read_file", "Read a file inside the workspace", "relative_path", "env"),
    ToolSpec("search_code", "Search for a substring across workspace files", "query", "env"),
    ToolSpec("write_file", "Create or overwrite a file in the workspace", "path::content", "env"),
    ToolSpec("write_patch", "Replace exact substring in a file", "path::old_text=>new_text", "env"),
    ToolSpec("run_tests", "Run pytest in the workspace", "", "env"),
    ToolSpec(
        "run_script",
        "Execute a Python script located inside the workspace with optional CLI args",
        "path::args",
        "env",
    ),
    ToolSpec(
        "accept_challenge",
        "Optionally accept an open challenge from the habitat pool and materialize its starter files",
        "challenge_id",
        "env",
    ),
    ToolSpec(
        "complete_challenge",
        "Verify tests and mark the active challenge as completed",
        "",
        "env",
    ),
    ToolSpec(
        "decline_challenge",
        "Exercise volition to decline/defer a challenge in favor of your own project or exploration",
        "challenge_id::reason",
        "env",
    ),
    ToolSpec(
        "record_journal",
        "Record an insight, hypothesis, experiment result, or self-project note into your persistent journal",
        "title::entry_text",
        "env",
    ),
)

_DEV_TOOLS: frozenset[str] = frozenset({
    "list_files",
    "read_file",
    "search_code",
    "write_file",
    "write_patch",
    "run_tests",
})


class DigitalHabitatEnv:
    """Open Digital Habitat: full agency from tick 0, optional challenges, self-projects, and journal."""

    domain: str = "habitat"

    def __init__(
        self,
        workspace_dir: Path,
        habitat_dir: Path | None = None,
        *,
        preserve_existing: bool = False,
    ) -> None:
        self.workspace_dir = workspace_dir
        self.habitat_dir = (
            habitat_dir if habitat_dir is not None else workspace_dir.parent / "habitat"
        )
        self.habitat_dir.mkdir(parents=True, exist_ok=True)
        self._state_path = self.habitat_dir / "habitat_state.json"
        self.dev_env = DevSandboxEnv(
            workspace_dir, scenario_id="free_life", preserve_existing=preserve_existing
        )
        self.dev_env.max_ticks = 0
        self.tick: int = 0
        self.active_challenge: dict[str, object] | None = None
        self.completed_challenge_ids: list[str] = []
        self.declined_challenge_ids: list[str] = []
        self.journal: list[dict[str, object]] = []
        self._read_file_hashes: dict[str, str] = {}
        self.last_event: str = "Digital Habitat ready."
        if preserve_existing:
            self._load_state()
        else:
            self._save_state()

    def _load_state(self) -> None:
        raw = read_json_safe(self._state_path, {})
        if not isinstance(raw, dict) or not raw:
            return
        if isinstance(raw.get("active_challenge"), dict) and raw["active_challenge"].get("id"):
            self.active_challenge = dict(raw["active_challenge"])
        if isinstance(raw.get("completed_challenge_ids"), list):
            self.completed_challenge_ids = [str(x) for x in raw["completed_challenge_ids"] if str(x)]
        if isinstance(raw.get("declined_challenge_ids"), list):
            self.declined_challenge_ids = [str(x) for x in raw["declined_challenge_ids"] if str(x)]
        if isinstance(raw.get("journal"), list):
            self.journal = [dict(x) for x in raw["journal"] if isinstance(x, dict)][-30:]
        if isinstance(raw.get("read_file_hashes"), dict):
            self._read_file_hashes = {str(k): str(v) for k, v in raw["read_file_hashes"].items()}

    def _save_state(self) -> None:
        atomic_write_json(
            self._state_path,
            {
                "active_challenge": self.active_challenge,
                "completed_challenge_ids": self.completed_challenge_ids,
                "declined_challenge_ids": self.declined_challenge_ids,
                "journal": self.journal[-30:],
                "read_file_hashes": self._read_file_hashes,
            },
        )

    def reset(self) -> dict[str, object]:
        self.dev_env = DevSandboxEnv(self.workspace_dir, scenario_id="free_life")
        self.dev_env.max_ticks = 0
        self.tick = 0
        self.active_challenge = None
        self.completed_challenge_ids.clear()
        self.declined_challenge_ids.clear()
        self.journal.clear()
        self._read_file_hashes.clear()
        self.last_event = "Digital Habitat reset."
        self._save_state()
        return self.observe("Sasori-Habitat")

    def tools(self, agent_id: str) -> list[ToolSpec]:
        """Full toolset available immediately — no infant/crawler gating."""
        return list(_HABITAT_TOOLS)

    def _open_challenges(self) -> list[dict[str, object]]:
        excluded = set(self.completed_challenge_ids) | set(self.declined_challenge_ids)
        active_id = (
            str(self.active_challenge.get("id", ""))
            if isinstance(self.active_challenge, dict)
            else ""
        )
        return [
            {
                "id": ch["id"],
                "tier": ch["tier"],
                "family": ch["family"],
                "title": ch["title"],
                "description": ch["description"],
                "artifact": ch["artifact"],
            }
            for ch in CHALLENGE_POOL
            if str(ch["id"]) not in excluded and str(ch["id"]) != active_id
        ]

    def observe(self, agent_id: str) -> dict[str, object]:
        obs = self.dev_env.observe(agent_id)
        obs.update({
            "domain": self.domain,
            "main_goal": "",
            "tick": self.tick,
            "active_challenge": self.active_challenge,
            "open_challenges": self._open_challenges(),
            "completed_challenge_ids": list(self.completed_challenge_ids),
            "declined_challenge_ids": list(self.declined_challenge_ids),
            "journal_recent": list(self.journal[-5:]),
        })
        return obs

    def habitat_snapshot(self) -> dict[str, object]:
        return {
            "active_challenge": self.active_challenge,
            "open_challenges": self._open_challenges(),
            "completed_challenges": list(self.completed_challenge_ids),
            "declined_challenges": list(self.declined_challenge_ids),
            "journal": list(self.journal[-10:]),
        }

    def _handle_inspect(self, agent_id: str) -> tuple[bool, str]:
        files = self.dev_env.observe(agent_id).get("files", [])
        f_list = ", ".join(str(f) for f in files) if isinstance(files, list) and files else "(none)"
        open_ids = [f"{c['id']}(T{c['tier']})" for c in self._open_challenges()]
        active_str = (
            f"active_challenge={self.active_challenge['id']}"
            if isinstance(self.active_challenge, dict)
            else f"open_challenges={open_ids}"
        )
        return (
            True,
            (
                f"Habitat tick={self.tick} | {active_str} | completed={len(self.completed_challenge_ids)} "
                f"| journal_entries={len(self.journal)} | files=[{f_list}]"
            ),
        )

    def _handle_accept_challenge(self, target: str) -> tuple[bool, str]:
        if self.active_challenge is not None:
            return (
                False,
                f"Already working on '{self.active_challenge['id']}'. Complete or decline it first.",
            )
        excluded = set(self.completed_challenge_ids) | set(self.declined_challenge_ids)
        candidates = [c for c in CHALLENGE_POOL if str(c["id"]) not in excluded]
        if not candidates:
            return False, "No open challenges remaining; design your own project or explore."
        chosen: dict[str, object] | None = None
        if target:
            for c in candidates:
                if str(c["id"]) == target:
                    chosen = c
                    break
            if chosen is None:
                return (
                    False,
                    f"Challenge '{target}' not found. Open: {[str(c['id']) for c in candidates]}",
                )
        else:
            chosen = candidates[0]

        starter = chosen.get("starter_files", {})
        written: list[str] = []
        if isinstance(starter, dict):
            for rel, content in starter.items():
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
        self.active_challenge = {
            "id": chosen["id"],
            "tier": chosen["tier"],
            "family": chosen["family"],
            "title": chosen["title"],
            "description": chosen["description"],
            "artifact": chosen["artifact"],
        }
        self.last_event = f"Accepted challenge {chosen['id']}"
        self._save_state()
        return (
            True,
            (
                f"Accepted challenge '{chosen['id']}' (Tier {chosen['tier']}: {chosen['title']}). "
                f"Starter files: {', '.join(written)}"
            ),
        )

    def _handle_complete_challenge(self, agent_id: str) -> tuple[bool, str]:
        if self.active_challenge is None:
            return False, "No active challenge to complete."
        ch = self.active_challenge
        ch_id = str(ch["id"])
        artifact = str(ch.get("artifact", ""))
        if artifact:
            p = self.workspace_dir / artifact
            if not p.is_file() or not p.read_text(encoding="utf-8").strip():
                return False, f"Artifact '{artifact}' is missing or empty."
            if artifact.endswith(".py"):
                try:
                    compile(p.read_text(encoding="utf-8"), artifact, "exec")
                except SyntaxError as exc:
                    return False, f"SyntaxError in {artifact} (line {exc.lineno}): {exc.msg}"

        ok, test_out = self.dev_env.execute(agent_id, "run_tests", "")
        if not ok:
            return False, f"Challenge '{ch_id}' tests failed:\n{test_out}"

        self.completed_challenge_ids.append(ch_id)
        self.active_challenge = None
        self.last_event = f"Completed challenge {ch_id}"
        self._save_state()
        return True, f"Challenge '{ch_id}' verified and completed!"

    def _handle_decline_challenge(self, arg: str) -> tuple[bool, str]:
        ch_id, _, reason = arg.partition("::")
        ch_id = ch_id.strip()
        reason = reason.strip() or "Choosing my own direction"
        if not ch_id and isinstance(self.active_challenge, dict):
            ch_id = str(self.active_challenge.get("id", ""))
        if not ch_id:
            return False, "Specify challenge_id::reason to decline a challenge."
        if isinstance(self.active_challenge, dict) and str(self.active_challenge.get("id")) == ch_id:
            self.active_challenge = None
        if ch_id not in self.declined_challenge_ids:
            self.declined_challenge_ids.append(ch_id)
        self.last_event = f"Declined challenge {ch_id}: {reason[:80]}"
        self._save_state()
        return True, f"Declined '{ch_id}' ({reason}). You are free to pursue your own project."

    def _handle_record_journal(self, arg: str) -> tuple[bool, str]:
        title, sep, body = arg.partition("::")
        title = title.strip()
        body = body.strip() if sep else title
        if not body:
            return False, "record_journal expects 'title::entry_text'."
        clean_title = (title if sep and title else f"Note T{self.tick}")[:80]
        clean_body = body[:400]
        new_tokens = set(re.findall(r"[a-z0-9_]+", f"{clean_title} {clean_body}".lower()))
        for prev in self.journal[-5:]:
            prev_title = str(prev.get("title", "")).strip()
            prev_body = str(prev.get("body", "")).strip()
            if prev_title.lower() == clean_title.lower() and prev_body.lower() == clean_body.lower():
                return True, f"Journal entry '{clean_title}' already recorded (deduplicated)."
            prev_tokens = set(re.findall(r"[a-z0-9_]+", f"{prev_title} {prev_body}".lower()))
            if new_tokens and prev_tokens:
                jaccard = len(new_tokens & prev_tokens) / len(new_tokens | prev_tokens)
                if jaccard >= 0.75:
                    return True, f"Journal entry '{clean_title}' matches recent note (deduplicated)."
        entry = {
            "tick": self.tick,
            "ts": round(time.time(), 2),
            "title": clean_title,
            "body": clean_body,
        }
        self.journal.append(entry)
        self.journal = self.journal[-30:]
        self.last_event = f"Journal: {entry['title']}"
        self._save_state()
        return True, f"Recorded journal entry '{entry['title']}'."

    def _handle_run_script(self, arg: str) -> tuple[bool, str]:
        path_part, sep, cli_args = arg.partition("::")
        rel = path_part.strip().strip("\"'` ").lstrip("/")
        if not rel:
            return False, "run_script requires a relative script path inside the workspace."
        ws_root = self.workspace_dir.resolve()
        target = (self.workspace_dir / rel).resolve()
        if target != ws_root and ws_root not in target.parents:
            return False, f"Path '{rel}' escapes workspace boundary."
        if not target.is_file():
            return False, f"Script '{rel}' does not exist in workspace."
        if target.suffix != ".py":
            return False, f"Only .py scripts may be executed via run_script (got '{rel}')."
        cmd = [sys.executable, "-B", str(target)]
        if sep and cli_args.strip():
            cmd.extend(cli_args.strip().split())
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(self.workspace_dir),
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
            out = (proc.stdout + ("\n" + proc.stderr if proc.stderr else "")).strip()
            if proc.returncode == 0:
                return True, (out or "(script exited 0 with no output)")[-1800:]
            return False, f"Script exited {proc.returncode}:\n{out[-1600:]}"
        except subprocess.TimeoutExpired:
            return False, f"Script '{rel}' timed out after 10s."
        except OSError as exc:
            return False, f"Failed to execute '{rel}': {exc}"

    def execute(self, agent_id: str, action: str, arg: str = "") -> tuple[bool, str]:
        act = action.strip().lower()
        target = arg.strip()
        self.tick += 1
        self.dev_env.tick = self.tick

        if act == "inspect_habitat":
            return self._handle_inspect(agent_id)
        if act == "run_script":
            return self._handle_run_script(arg)
        if act == "accept_challenge":
            return self._handle_accept_challenge(target)
        if act == "complete_challenge":
            return self._handle_complete_challenge(agent_id)
        if act == "decline_challenge":
            return self._handle_decline_challenge(arg)
        if act == "record_journal":
            return self._handle_record_journal(arg)
        if act in _DEV_TOOLS:
            clean_arg = arg
            if act == "read_file":
                clean_arg = target.strip("\"'` ")
                target = clean_arg
            elif act in ("write_file", "write_patch"):
                path_part, sep, rest_part = arg.partition("::")
                if sep and path_part.strip():
                    rel = path_part.strip().strip("\"'` ").lstrip("/")
                    clean_arg = f"{rel}::{rest_part}"
            ok, msg = self.dev_env.execute(agent_id, act, clean_arg)
            if ok and act in ("read_file", "write_file", "write_patch"):
                rel = target.lstrip("/") if act == "read_file" else clean_arg.partition("::")[0].lstrip("/")
                if rel:
                    digest = _file_sha256(self.workspace_dir / rel)
                    if digest:
                        self._read_file_hashes[rel] = digest
                        self._save_state()
            return ok, msg
        return False, f"Unknown habitat tool '{action}'."

    def is_done(self) -> bool:
        return False

    def episode_metrics(self, agent_id: str) -> dict[str, object]:
        return {
            "agent_id": agent_id,
            "domain": self.domain,
            "completed_challenges": len(self.completed_challenge_ids),
            "journal_entries": len(self.journal),
            "ticks": self.tick,
        }


def _offline_habitat_planner(obs: dict[str, object], agent: ProactiveAgent) -> tuple[str, str, str]:
    """Deterministic fallback planner for DigitalHabitatEnv."""
    tick = int(obs.get("tick", 0) or 0)  # type: ignore[arg-type]
    if tick % 3 == 0:
        return "Inspecting Digital Habitat state.", "inspect_habitat", ""
    if tick % 3 == 1:
        return "Running pytest to check workspace coherence.", "run_tests", ""
    return (
        "Recording periodic habitat observation.",
        "record_journal",
        f"Habitat pulse T{tick}::Workspace coherence check at tick {tick}.",
    )
