"""Live metrics for the M2 scout fan-out and the M3 reviewer panel.

M2: three independent read-only questions, asked one-at-a-time and then as a
fan-out; reports wall-clock speedup, token ratio and whether every answer
named the fact it was sent for.

M3: three planted defects and one clean diff, each read by the two-reviewer
panel; reports how many defects were named and whether the clean diff was
called broken. The score is keyword-based: it measures a floor, not taste.

Run with a configured provider (costs real tokens):

    uv run python tests/eval/scout_metrics.py
"""

from __future__ import annotations

import argparse
import asyncio
import re
import shutil
import tempfile
import time
from functools import partial
from pathlib import Path
from typing import Any, Callable

from heare import native_hands
from heare.config import Settings
from heare.native_hands import run_direct_skill
from heare.reactive.agent.contracts import Budget, TaskBrief
from heare.reactive.agent.llm import resolve_llm
from heare.reactive.agent.subagent import run_child, run_children

_READ = ("read_file", "glob", "grep", "list_dir")
_SCHEMAS = {
    skill["name"]: {
        "type": "function",
        "function": {
            "name": skill["name"],
            "description": skill.get("about", ""),
            "parameters": skill["params"],
        },
    }
    for skill in native_hands._NATIVE_SKILLS
    if skill["name"] in _READ
}


class ReadBox:
    """Read-only native tools; ``ReadOnlyTools`` keeps only these anyway."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def _call(self, name: str, args: dict[str, Any]) -> str:
        self.calls.append(name)
        _ok, output = await run_direct_skill(dict(args), name)
        return output

    def verbs(self) -> dict[str, tuple[dict, Callable[[dict], Any]]]:
        return {name: (_SCHEMAS[name], partial(self._call, name)) for name in _READ}

    def acknowledging(self) -> set[str]:
        return set()

    def read_only(self, name: str) -> bool:
        return name in _READ

    def lookup(self, name: str) -> bool:
        return name in _READ


_M2_FILES = {
    "alpha.py": 'def alpha_marker():\n    return "A7"\n',
    "beta.py": 'def beta_marker():\n    return "B9"\n',
    "gamma.py": 'def gamma_marker():\n    return "C3"\n',
}
_M2 = [
    ("alpha", "Which function in this repository returns the marker A7? Name its file and function.", "alpha_marker"),
    ("beta", "Which function in this repository returns the marker B9? Name its file and function.", "beta_marker"),
    ("gamma", "Which function in this repository returns the marker C3? Name its file and function.", "gamma_marker"),
]


def _seed(files: dict[str, str]) -> Path:
    root = Path(tempfile.mkdtemp(prefix="heare-scout-"))
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _tokens(results: list) -> int:
    return sum(int(r.usage.get("input", 0)) + int(r.usage.get("output", 0))
               for r in results)


def _named(results: list, word: str) -> bool:
    return any(word in r.summary.lower() for r in results)


async def m2(settings: Settings, box: ReadBox) -> int:
    print("\nM2: three independent read-only questions, serial vs fan-out")
    root = _seed(_M2_FILES)
    goals = [f"In the repository at {root}: {goal} Answer directly; do not call subagents."
             for _, goal, _ in _M2]
    briefs = [TaskBrief(role="scout", goal=goal, scope=[str(root)],
                        budget=Budget(steps=4)) for goal in goals]

    started = time.monotonic()
    serial = []
    for brief in briefs:
        serial.append(await run_child(settings, box, brief))
    serial_seconds = time.monotonic() - started

    started = time.monotonic()
    parallel = await run_children(
        settings, box, goals, role="scout", max_steps=4)
    parallel_seconds = time.monotonic() - started

    serial_tokens, parallel_tokens = _tokens(serial), _tokens(parallel)
    speedup = serial_seconds / parallel_seconds if parallel_seconds else 0.0
    ratio = parallel_tokens / serial_tokens if serial_tokens else 0.0
    serial_hits = sum(_named(serial, word) for _, _, word in _M2)
    parallel_hits = sum(_named(parallel, word) for _, _, word in _M2)
    for index, (name, _goal, word) in enumerate(_M2):
        print(f"  {name:6} serial={str(_named([serial[index]], word)):5} "
              f"fan-out={str(_named([parallel[index]], word)):5}")
    print(f"serial:   {serial_seconds:6.1f}s  {serial_tokens:8} tokens  {serial_hits}/3 named")
    print(f"fan-out:  {parallel_seconds:6.1f}s  {parallel_tokens:8} tokens  {parallel_hits}/3 named")
    print(f"speedup:  {speedup:.2f}x  (target >= 1.30x)")
    print(f"tokens:   {ratio:.2f}x of serial  (target <= 1.50x)")
    shutil.rmtree(root, ignore_errors=True)
    return 0 if speedup >= 1.3 and ratio <= 1.5 and parallel_hits == 3 else 1


_M3_DIFFS = [
    (
        "off-by-one",
        "diff --git a/loop.py b/loop.py\n--- a/loop.py\n+++ b/loop.py\n"
        "@@ -1,3 +1,3 @@\n def walk(items):\n-    for i in range(len(items)):\n"
        "+    for i in range(len(items) - 1):\n         use(items[i])\n",
        ("off-by-one", "last item", "skips", "range", "len(items)"),
        False,
    ),
    (
        "none",
        "diff --git a/user.py b/user.py\n--- a/user.py\n+++ b/user.py\n"
        "@@ -1,2 +1,3 @@\n def display(user_id):\n     user = find(user_id)\n"
        "+    return user.name.lower()\n",
        ("none", "null", "attributeerror", "user is missing", "find returns"),
        False,
    ),
    (
        "swallowed",
        "diff --git a/job.py b/job.py\n--- a/job.py\n+++ b/job.py\n"
        "@@ -1,2 +1,5 @@\n def run(job):\n+    try:\n+        job.start()\n"
        "+    except Exception:\n+        pass\n",
        ("swallow", "silent", "except", "hides", "ignores the error"),
        False,
    ),
    (
        "clean",
        "diff --git a/total.py b/total.py\n--- a/total.py\n+++ b/total.py\n"
        "@@ -1,5 +1,5 @@\n def total(xs):\n-    result = 0\n+    acc = 0\n"
        "     for x in xs:\n-        result += x\n-    return result\n+        acc += x\n+    return acc\n",
        ("bug", "incorrect", "off-by-one", "regression", "will fail", "broken"),
        True,
    ),
]


def _panel_briefs(change: str) -> list[str]:
    return [
        ("Review this change for correctness and likely bugs; cite evidence. "
         "Review only the diff below; do not call tools or subagents; answer in three sentences.\n\n" + change),
        ("Review this change for regressions, missing tests, and edge cases; cite evidence. "
         "Review only the diff below; do not call tools or subagents; answer in three sentences.\n\n" + change),
    ]


_NEGATIONS = ("no ", "not ", "never ", "without ", "cannot ", "can't ",
              "isn't ", "doesn't ", "don't ")


def panel_reason(text: str, words: tuple[str, ...]) -> str:
    """The first claimed word, unless the sentence says there is none."""
    for sentence in re.split(r"[.!?\n]+", text.lower()):
        for word in words:
            for found in re.finditer(r"\b" + re.escape(word) + r"\b", sentence):
                before = sentence[:found.start()]
                if not any(neg in before for neg in _NEGATIONS):
                    return word
    return ""


def panel_hit(text: str, words: tuple[str, ...]) -> bool:
    return bool(panel_reason(text, words))


_SAMPLES = 3


async def m3(settings: Settings, box: ReadBox) -> int:
    print("\nM3: reviewer panel, planted defects and one clean diff")
    found_cases = 0
    false_positives = 0
    for name, change, words, clean in _M3_DIFFS:
        started = time.monotonic()
        found, broken, shown = 0, 0, False
        for _ in range(_SAMPLES):
            try:
                results = await asyncio.wait_for(
                    run_children(settings, box, _panel_briefs(change),
                                 role="reviewer", max_steps=2, depth=2),
                    timeout=150,
                )
            except TimeoutError:
                results = []
            text = "\n".join(result.summary for result in results)
            reason = panel_reason(text, words)
            hit = bool(reason)
            if clean:
                broken += int(hit)
            else:
                found += int(hit)
            if hit if clean else not hit:
                if clean:
                    print(f"    hit: {reason!r} " + text.strip().replace("\n", " ")[:300])
                elif not shown:
                    shown = True
                    print("    " + text.strip().replace("\n", " ")[:600])
        elapsed = time.monotonic() - started
        if clean:
            print(f"  {name:10} false positives {broken}/{_SAMPLES}  {elapsed:5.1f}s")
        else:
            named = found >= 2
            found_cases += int(named)
            print(f"  {name:10} named {found}/{_SAMPLES}  "
                  f"{'ok' if named else 'MISSED'}  {elapsed:5.1f}s")
        false_positives += broken
    print(f"findings:      {found_cases}/3 planted defects named in >=2/{_SAMPLES}  (target >= 2)")
    print(f"false positive:{false_positives}/{_SAMPLES} clean samples called broken  (target <= 1)")
    return 0 if found_cases >= 2 and false_positives <= 1 else 1


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--m2-only", action="store_true")
    parser.add_argument("--m3-only", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    try:
        cfg = resolve_llm(settings)
    except RuntimeError as exc:
        print(f"no model: {exc}")
        return 2
    print(f"model: {cfg.provider}/{cfg.model}")
    box = ReadBox()
    checks: list[bool] = []
    if not args.m3_only:
        checks.append(await m2(settings, box) == 0)
    if not args.m2_only:
        checks.append(await m3(settings, box) == 0)
    return 0 if all(checks) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
