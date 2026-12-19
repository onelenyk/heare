"""What a part can do, as the part itself says it — and a call that gets an answer.

A part brings its skills in its knock: a name, a line about it, its
parameters as a JSON schema, and what it does to the world (``effect``).
The brain checks the *form* of a skill and nothing of its meaning: a new
sensor is a new skill in the part, never a change here. The hands take the
skills as tools as they are.

``effect`` is for leave: ``read`` and ``harmless`` are done at once,
``change`` goes through the judge. The person vouches for a part's honesty
about it when they let the part in; a part whose ``change`` skills are not
what was let in is asked about again (``Trust``).

A call is delivered as a ``call`` event to the part and waits for the part's
answer (``Calls``). A skill that knows it takes longer than a call says so in
its knock (``within``) and is waited for that long.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import re
from collections.abc import Callable
from pathlib import Path

EFFECTS = ("read", "harmless", "change")
TIERS = ("read", "write", "exec")
APPROVALS = ("brain", "part", "none")
MAX_SKILLS = 32
MAX_ABOUT = 300
MAX_PARAMS = 4096
NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
CALL_S = 5.0
# A skill that takes longer than a call says so in its knock and gets that
# long instead of CALL_S; the line is where a stuck part stops being paid for.
MIN_WITHIN = 1.0
MAX_WITHIN = 30.0
MAX_EXEC_WITHIN = 300.0
# What the hands may be asked to turn a parameter into before a call.
RENDER_FORMS = ("mono",)
MAX_SIDE = 256
MAX_RULES = 4


def checked(raw: object) -> list[dict]:
    """The skills a knock offers, those of a right form; the rest dropped."""
    if not isinstance(raw, list):
        return []
    found: list[dict] = []
    for skill in raw[:MAX_SKILLS]:
        if not isinstance(skill, dict):
            continue
        name, about = skill.get("name"), skill.get("about")
        params = skill.get("params") or {"type": "object", "properties": {}}
        if not (isinstance(name, str) and NAME.match(name)):
            continue
        if not isinstance(about, str) or not about.strip():
            continue
        if skill.get("effect") not in EFFECTS:
            continue
        if not isinstance(params, dict) or params.get("type") != "object":
            continue
        if len(json.dumps(params, ensure_ascii=False)) > MAX_PARAMS:
            continue
        if name in {s["name"] for s in found}:
            continue
        kept = {"name": name, "about": about.strip()[:MAX_ABOUT],
                "params": params, "effect": skill["effect"]}
        # What the call does and who asks: the brain reads both as they came.
        tier = skill.get("tier")
        if tier is not None:
            if not isinstance(tier, str) or tier not in TIERS:
                continue
            kept["tier"] = tier
        approval = skill.get("approval")
        if approval is not None:
            if not isinstance(approval, str) or approval not in APPROVALS:
                continue
            kept["approval"] = approval
        within = _within(skill.get("within"), tier=tier)
        if within is False:
            continue
        if within is not None:
            kept["within"] = within
        render = _render(skill.get("render"), params)
        if render is False:
            continue
        if render:
            kept["render"] = render
        found.append(kept)
    return found


def _within(raw: object, *, tier: str | None = None) -> float | None | bool:
    """How long a skill needs, in seconds; None when it says nothing, False
    when what it says is not a number of seconds a call may wait."""
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return False
    limit = MAX_EXEC_WITHIN if tier == "exec" else MAX_WITHIN
    if not MIN_WITHIN <= raw <= limit:
        return False
    return float(raw)


def _render(raw: object, params: dict) -> dict | bool | None:
    """What a skill asks the hands to turn its parameters into, checked for
    form: a parameter it has, and for each either one rule (the parameter
    itself) or a list of rules that find ``key`` deep inside it, in objects
    that match ``where``. False: refused."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        return False
    named = params.get("properties") or {}
    found: dict = {}
    for param, spec in raw.items():
        if param not in named:
            return False
        if isinstance(spec, list):
            rules = [_rule(rule, deep=True) for rule in spec]
            if not spec or len(spec) > MAX_RULES or any(rule is None for rule in rules):
                return False
            found[param] = rules
        else:
            rule = _rule(spec, deep=False)
            if rule is None:
                return False
            found[param] = rule
    return found


def _rule(spec: object, deep: bool) -> dict | None:
    if not isinstance(spec, dict) or spec.get("to") not in RENDER_FORMS:
        return None
    width, height = spec.get("width"), spec.get("height")
    if not all(isinstance(n, int) and 1 <= n <= MAX_SIDE for n in (width, height)):
        return None
    rule = {"to": spec["to"], "width": width, "height": height}
    if deep:
        key, target, where = spec.get("key"), spec.get("as"), spec.get("where") or {}
        if not (isinstance(key, str) and NAME.match(key) and isinstance(target, str)
                and NAME.match(target) and isinstance(where, dict) and len(where) <= 3
                and all(isinstance(k, str) and isinstance(v, str) for k, v in where.items())):
            return None
        rule.update(deep=True, key=key, where=dict(where), **{"as": target})
    else:
        target = spec.get("as") or ""
        if target and not (isinstance(target, str) and NAME.match(target)):
            return None
        rule["as"] = target or None
    return rule


FINGERPRINT_FIELDS = ("name", "effect", "params", "tier", "approval", "within", "render")


def fingerprint(skills: list[dict]) -> str:
    """What the person vouched for: the part's whole skill set.

    A harmless skill can still act, so a change to any of them is a change
    to what was let in — not only the ones that say ``change``.
    """
    offers = sorted(
        json.dumps(
            {field: s[field] for field in FINGERPRINT_FIELDS if field in s},
            sort_keys=True,
        )
        for s in skills
    )
    return hashlib.sha256(json.dumps(offers).encode()).hexdigest()[:16]


def shape_fingerprint(shape: dict | None) -> str:
    """The part as it was let in: its channel, forms, ears and yes."""
    fields = (
        str((shape or {}).get("channel") or ""),
        sorted(str(form) for form in (shape or {}).get("forms") or []),
        str((shape or {}).get("hears") or "own"),
        bool((shape or {}).get("approves")),
    )
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()[:16]


class Trust:
    """What each part was let in with: its changing skills and its shape."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def _read(self) -> dict[str, object]:
        try:
            found = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    def same(self, pid: str, skills: list[dict], shape: dict | None = None) -> bool:
        """True when neither the world-changing skills nor the part's shape
        are new since the person's yes.

        An entry written before shapes were kept is a plain skills hash:
        it is treated as skills-only trust and rewritten in the new form.
        A part trusted before skills were kept has nothing written yet: its
        skills are written now, as the trust it already had."""
        known = self._read()
        if pid not in known:
            self.keep(pid, skills, shape)
            return True
        entry = known[pid]
        if isinstance(entry, str):
            if entry != fingerprint(skills):
                return False
            self.keep(pid, skills, shape)
            return True
        if not isinstance(entry, dict):
            return False
        if entry.get("skills") != fingerprint(skills):
            return False
        saved_shape = entry.get("shape")
        if saved_shape is None:
            self.keep(pid, skills, shape)
            return True
        return saved_shape == shape_fingerprint(shape)

    def keep(self, pid: str, skills: list[dict], shape: dict | None = None) -> None:
        known = self._read()
        known[pid] = {
            "skills": fingerprint(skills),
            "shape": None if shape is None else shape_fingerprint(shape),
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(known, ensure_ascii=False, sort_keys=True),
                              encoding="utf-8")


class Calls:
    """Calls sent to parts, waiting for their answers."""

    def __init__(self, cancel: Callable[[str, int], None] | None = None) -> None:
        self._ids = itertools.count(1)
        self._waiting: dict[int, tuple[str, asyncio.Future]] = {}
        self._cancel = cancel

    def open(self, pid: str) -> tuple[int, asyncio.Future]:
        call_id = next(self._ids)
        future = asyncio.get_running_loop().create_future()
        self._waiting[call_id] = (pid, future)
        return call_id, future

    def _cancel_wait(self, call_id: int) -> None:
        if self._cancel is None:
            return
        waiting = self._waiting.get(call_id)
        if waiting is None:
            return
        try:
            self._cancel(waiting[0], call_id)
        except Exception:
            pass

    async def wait(self, call_id: int, future: asyncio.Future,
                   seconds: float | None = None) -> dict:
        try:
            return await asyncio.wait_for(asyncio.shield(future),
                                          CALL_S if seconds is None else seconds)
        except TimeoutError:
            self._cancel_wait(call_id)
            return {"ok": False, "result": "the part did not answer"}
        except asyncio.CancelledError:
            self._cancel_wait(call_id)
            raise
        finally:
            self._waiting.pop(call_id, None)

    def answer(self, call_id: int, pid: str, ok: bool, result: object) -> bool:
        """The part's answer; False when no call of that id waits for that part."""
        waiting = self._waiting.get(call_id)
        if waiting is None or waiting[0] != pid or waiting[1].done():
            return False
        waiting[1].set_result({"ok": bool(ok), "result": result})
        return True
