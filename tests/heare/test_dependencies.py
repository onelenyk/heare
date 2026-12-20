"""The shape of the new app, enforced.

Three rules, and the reason for each is the old app: a core that 29
things were assigned onto from two files, parts that reached into each
other, and no line anyone could point at and say "that side knows
nothing about this side".

* ``heare.core`` imports the standard library and itself. Nothing else.
* A part imports the core, its own package, and third-party libraries —
  never another part.
* Nothing under ``heare/`` imports ``src``.

``heare.app`` and ``heare.listener`` are the two places allowed to know
several parts: one assembles the app, the other is the tool that listens
to it. ``heare.keys`` is a leaf any part may read a secret through.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "packages"
KNOW_EVERYTHING = {"app", "listener", "brain"}
# Leaf modules any part may read: the key store, the provider registry the
# door and the model must agree on, the laws every prompt speaks under, and
# the hands' life — a hand handing work on (Handoff) is said the same way by
# the hand, the body behind the door and the router.
# heare.words puts the catalog into a page: the brain's door and the keeper's
# form hand theirs out the same way.
# heare.wire is what a provider needs on the wire beyond the key (opencode's
# session): the brain's model and the parts' own one (heare.talk) send it alike.
LEAVES = {"heare.keys", "heare.laws", "heare.providers", "heare.hand", "heare.words",
          "heare.wire", "heare.logs"}
# The core may grow, but not into the tangle it replaces. If this fails,
# something in the core is a part. Raised deliberately for the question
# channel (an executor asking the person mid-work), not by drift; on
# 27 October 2026 for i18n — the core speaks to the person, so it says it
# in their language; for the lookup loop; and for the speaking phase; on
# 28 October 2026 for the catch-all deadline on one piece of work, and for
# lifting the look-up loop out of _exchange (a method costs its signature
# and docstring; _exchange fell from 150 lines to 91), and for the timings
# on the said event (seconds, first, calls, looked). On 29 October 2026 for
# the turn-wide failure guard (a turn always ends in words and an event) and
# for the Outcome a hand returns when its work failed or was stopped, and for
# the live words/judge accessor (a language change counts from the next turn).
# On 31 October 2026 for carrying a turn's own quality signals (the ``fields``
# argument on ``Memory.keep`` and the said dict built once and used twice),
# for keeping what really went out (the last turn's messages, a task's brief),
# and for a model's own words after an act, instead of a catalog's. On
# 9 November 2026 for the executor's own id and machine: the pid is who does
# the work, the channel only says what kind of hands it is — and for the
# origin machine of the utterance and the hand the model named on the Task.
# On 10 November 2026 for ``person`` on the heard event: the engine's own
# remark comes back as heard, and without the flag it counted as the person
# answering — the gap only ever narrowed and a want was «carried» at once.
# On 15 November 2026 for the verb on a Task: «відкоти» is an order a hand
# knows by name, not a sentence for a model to route and reword — and for the
# session a task goes on with: «продовж ту, де був нотпад» names one.
# +20 for Stage 2 LangGraph interrupt/resume routing in Core before Stage 4 cleanup.
# +70 on 9 December 2026: P0 made «стоп» reach the part that owns the task
# (instead of a `_jobs` map that was never filled), and P1 added the run
# mirror: run_id/plan on Task, steer/interrupt through the part, and the
# run's plan in _known. +90 more for P3: Permission carries detail/tier,
# Core._ask owns once/task/session grants and restricted paths, and the
# page can answer with a scope. See forms.Permission, State.grants and
# _ask in conversation.py. +14 on 10 December 2026: a result is redacted by
# its content too, not only by the path it names, and id_ed25519/.netrc and
# .heare/memory are always asked. See forms._SECRET_TEXT and public_result.
# +10 on 10 December 2026: a child's action asks on its own task, so one
# child's no does not hold another. See Core.ask_child. +8 on 10 December
# 2026: «стоп» reaches child runs through a hook the assembly installs.
# +12 on 11 December 2026: the model owns the conversation buffer; Core only
# reads it, with a fallback for models that have none. +18 on 11 December
# 2026: a child question times out instead of holding the one gate, and a
# task-scoped yes ends with the turn that gave it. See Core.ask_child,
# Core.ask_action and _turn_serial.
# +6 on 11 December 2026: more secret shapes — restricted paths gain
# .npmrc/.pypirc/.git-credentials/id_ecdsa/id_dsa/.kube/kubeconfig, and
# _SECRET_TEXT gains gsk_ keys and Telegram tokens, so a result that prints a
# credential is redacted. See forms._RESTRICTED and forms._SECRET_TEXT.
CORE_LINES = 1660


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            if node.module == "heare":
                # ``from heare import keys`` names a module, not the package.
                found.update(f"heare.{alias.name}" for alias in node.names)
            else:
                found.add(node.module)
    return found


def _part(path: Path) -> str:
    """The part a file belongs to: ``core``, ``channels.voice``, ``memory``…

    Files live under ``packages/<distribution>/heare/…``; the part is what
    comes after ``heare``, so the distribution a part ships in never
    changes its name.
    """
    inner = path.relative_to(ROOT).with_suffix("").parts[2:]
    if len(inner) == 1:
        return inner[0]
    if inner[0] in ("channels", "reactive") and len(inner) > 2:
        return f"{inner[0]}.{inner[1]}"
    return inner[0]


def _is_assembly(path: Path) -> bool:
    """A body at the top of a distribution (or plugin modules) — it wires parts together."""
    parts = path.relative_to(ROOT).with_suffix("").parts
    return len(parts) == 3 or (len(parts) >= 4 and parts[2] == "plugins")


def _files() -> list[Path]:
    return [p for p in ROOT.rglob("*.py") if "__pycache__" not in p.parts]


def test_nothing_new_imports_the_old_app():
    guilty = [
        str(p.relative_to(ROOT)) for p in _files()
        if any(m == "src" or m.startswith("src.") for m in _imports(p))
    ]
    assert not guilty, f"imports src: {guilty}"


def test_the_core_imports_only_itself_and_the_standard_library():
    guilty = []
    for path in (ROOT / "heare" / "heare" / "core").rglob("*.py"):
        for module in _imports(path):
            top = module.split(".")[0]
            if module.startswith("heare.core") or top in sys.stdlib_module_names:
                continue
            guilty.append(f"{path.name}: {module}")
    assert not guilty, f"the core reaches outside itself: {guilty}"


def test_a_part_imports_only_the_core_and_itself():
    guilty = []
    for path in _files():
        part = _part(path)
        if part in KNOW_EVERYTHING or part == "core" or _is_assembly(path):
            continue
        for module in _imports(path):
            if not module.startswith("heare"):
                continue
            if module.startswith("heare.core") or module in LEAVES:
                continue
            if module.startswith(f"heare.{part}"):
                continue
            guilty.append(f"{path.relative_to(ROOT)}: {module}")
    assert not guilty, f"a part reaches into another part: {guilty}"


def test_plugins_do_not_import_each_other():
    root = ROOT / "heare" / "heare" / "plugins"
    guilty = []
    for path in root.rglob("*.py"):
        owner = path.relative_to(root).parts[0]
        for module in _imports(path):
            if not module.startswith("heare.plugins."):
                continue
            target = module.split(".")[2] if len(module.split(".")) > 2 else ""
            if target != owner:
                guilty.append(f"{path.relative_to(ROOT)}: {module}")
    assert not guilty, f"a plugin reaches into another plugin: {guilty}"


def test_the_core_stays_small():
    lines = sum(
        len(p.read_text(encoding="utf-8").splitlines())
        for p in (ROOT / "heare" / "heare" / "core").rglob("*.py")
    )
    assert lines <= CORE_LINES, f"the core is {lines} lines"
