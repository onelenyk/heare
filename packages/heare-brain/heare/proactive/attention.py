"""Qualitative working memory for the engine (VERSION = 3).

Scalar physics (care, pressing, energy, speak cost, habituation curves) is
gone. Attention holds up to ``HELD_AT_MOST`` open ``Thing`` entries plus a
``trace`` of recently finished names, and hands the model one plain English
sentence without numbers. Nothing here speaks, knows the store, or touches
the network.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

THING_KINDS = {"task", "person", "project", "promise", "place", "self"}

APPRAISE = {
    "task_opened": "alive",
    "task_done": "done",
    "task_failed": "failed",
    "plan_said": "alive",
}

HELD_AT_MOST = 12
TRACE_KEPT = 50
VERSION = 3


@dataclass
class Thing:
    id: str
    kind: str
    label: str
    state: str = "alive"
    born_at: float = 0.0
    last_raised_at: float | None = None
    raise_count: int = 0
    carried: bool = False
    evaluated: bool = False


@dataclass
class Attention:
    """Qualitative open-loop working memory. Only ``engine/`` imports this."""

    t: float = 0.0
    things: list[Thing] = field(default_factory=list)
    trace: list[str] = field(default_factory=list)
    last_spoken: str | None = None

    def thing(self, thing_id: str) -> Thing | None:
        for item in self.things:
            if item.id == thing_id:
                return item
        return None

    def _active(self) -> list[Thing]:
        return [item for item in self.things if item.state in ("alive", "failed")]

    def _record_trace(self, label: str) -> None:
        clean = (label or "").strip()
        if not clean:
            return
        self.trace.append(clean)
        if len(self.trace) > TRACE_KEPT:
            self.trace = self.trace[-TRACE_KEPT:]

    def _trim(self) -> None:
        active = self._active()
        if len(active) <= HELD_AT_MOST:
            return
        # Drop carried or already-raised oldest entries first, then oldest alive.
        ranked = sorted(
            active,
            key=lambda item: (
                0 if item.state == "failed" and not item.carried else 1,
                0 if not item.carried else 1,
                0 if item.raise_count == 0 else 1,
                -item.born_at,
            ),
        )
        keep_ids = {item.id for item in ranked[:HELD_AT_MOST]}
        for item in active:
            if item.id not in keep_ids:
                item.state = "released"
                if self.last_spoken == item.id:
                    self.last_spoken = None
        self.things = [item for item in self.things if item.state in ("alive", "failed")]

    def feed(self, event: str, *, thing_id: str, kind: str = "task", label: str = "") -> None:
        if event not in APPRAISE:
            return
        target_state = APPRAISE[event]
        existing = self.thing(thing_id)

        if target_state == "done":
            name = label or (existing.label if existing is not None else thing_id)
            if existing is not None:
                existing.state = "done"
                self.things = [item for item in self.things if item.id != thing_id]
            if self.last_spoken == thing_id:
                self.last_spoken = None
            self._record_trace(name)
            return

        safe_kind = kind if kind in THING_KINDS else "task"
        if existing is None:
            self.things.append(
                Thing(
                    id=thing_id,
                    kind=safe_kind,
                    label=label or thing_id,
                    state=target_state,
                    born_at=self.t,
                    evaluated=False,
                )
            )
        else:
            if event == "task_opened" and existing.state in ("alive", "failed"):
                return
            if label:
                existing.label = label
            existing.state = target_state
            existing.carried = False
            existing.evaluated = False
        self._trim()

    def tick(self, dt: float) -> None:
        if dt > 0:
            self.t += float(dt)

    def hottest(self) -> Thing | None:
        """Highest-priority unevaluated open loop: failed tasks first, then newest."""
        candidates = [
            item
            for item in self._active()
            if not item.carried and not item.evaluated
        ]
        if not candidates:
            return None
        candidates.sort(
            key=lambda item: (
                0 if item.state == "failed" else 1,
                item.raise_count,
                -item.born_at,
            )
        )
        return candidates[0]

    def spoke(self, thing_id: str, *, spent: bool = True) -> None:
        _ = spent
        item = self.thing(thing_id)
        if item is None:
            return
        item.raise_count += 1
        item.last_raised_at = self.t
        item.evaluated = True
        self.last_spoken = thing_id

    def engage(self, thing_id: str) -> None:
        item = self.thing(thing_id)
        if item is not None:
            item.carried = True
            item.evaluated = True
        if self.last_spoken == thing_id:
            self.last_spoken = None

    def ignored(self) -> None:
        if self.last_spoken is not None:
            item = self.thing(self.last_spoken)
            if item is not None:
                item.evaluated = True
            self.last_spoken = None

    def state(self) -> str:
        """One concise English sentence for the model, with no numbers."""
        active = [item for item in self._active() if not item.carried]
        parts: list[str] = []
        if active:
            ordered = sorted(
                active,
                key=lambda item: (0 if item.state == "failed" else 1, -item.born_at),
            )
            labels = "; ".join(item.label or item.id for item in ordered[:3])
            parts.append(f"Open on your mind: {labels}.")
        if self.trace:
            parts.append(f"Recently finished: {self.trace[-1]}.")
        return " ".join(parts)

    def merge(self, keep: str, drop: str, label: str = "") -> bool:
        if keep == drop:
            return False
        kept = self.thing(keep)
        dropped = self.thing(drop)
        if kept is None or dropped is None:
            return False
        if label:
            kept.label = label
        if dropped.state == "failed":
            kept.state = "failed"
        kept.born_at = min(kept.born_at, dropped.born_at)
        kept.raise_count = max(kept.raise_count, dropped.raise_count)
        if dropped.last_raised_at is not None:
            if kept.last_raised_at is None or dropped.last_raised_at > kept.last_raised_at:
                kept.last_raised_at = dropped.last_raised_at
        kept.carried = kept.carried or dropped.carried
        kept.evaluated = kept.evaluated and dropped.evaluated
        self.things = [item for item in self.things if item.id != drop]
        if self.last_spoken == drop:
            self.last_spoken = keep
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": VERSION,
            "t": self.t,
            "things": [asdict(item) for item in self._active()],
            "trace": list(self.trace[-TRACE_KEPT:]),
            "last_spoken": self.last_spoken,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Attention:
        if not isinstance(data, dict):
            return cls()
        t = float(data.get("t") or 0.0)
        trace = [str(x) for x in (data.get("trace") or []) if isinstance(x, str)][-TRACE_KEPT:]
        last_spoken = data.get("last_spoken")
        if not isinstance(last_spoken, str):
            last_spoken = None

        version = int(data.get("version") or 1)
        raw_things = data.get("things") or []
        things: list[Thing] = []

        if version >= 3:
            for row in raw_things:
                if not isinstance(row, dict) or not row.get("id"):
                    continue
                state = str(row.get("state") or "alive")
                if state not in ("alive", "failed"):
                    continue
                things.append(
                    Thing(
                        id=str(row["id"]),
                        kind=str(row.get("kind") or "task"),
                        label=str(row.get("label") or row["id"]),
                        state=state,
                        born_at=float(row.get("born_at") or 0.0),
                        last_raised_at=(
                            float(row["last_raised_at"])
                            if row.get("last_raised_at") is not None
                            else None
                        ),
                        raise_count=int(row.get("raise_count") or 0),
                        carried=bool(row.get("carried", False)),
                        evaluated=bool(row.get("evaluated", False)),
                    )
                )
        else:
            # Migrate v1/v2 JSON (things + scalar wants) into qualitative v3 Thing entries.
            wants_by_id: dict[str, dict[str, Any]] = {}
            for want in data.get("wants") or []:
                if isinstance(want, dict) and want.get("thing_id"):
                    tid = str(want["thing_id"])
                    if tid not in wants_by_id:
                        wants_by_id[tid] = want
            for row in raw_things:
                if not isinstance(row, dict) or not row.get("id"):
                    continue
                if str(row.get("state") or "alive") != "alive":
                    continue
                tid = str(row["id"])
                w = wants_by_id.get(tid, {})
                said = int(w.get("said") or 0)
                things.append(
                    Thing(
                        id=tid,
                        kind=str(row.get("kind") or "task"),
                        label=str(row.get("label") or tid),
                        state="alive",
                        born_at=float(w.get("born") or 0.0),
                        last_raised_at=t if said > 0 else None,
                        raise_count=said,
                        carried=bool(w.get("carried", False)),
                        evaluated=said > 0,
                    )
                )

        att = cls(t=t, things=things, trace=trace, last_spoken=last_spoken)
        att._trim()
        if att.last_spoken is not None and att.thing(att.last_spoken) is None:
            att.last_spoken = None
        return att

    def save(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: Path) -> Attention:
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        return cls.from_dict(raw)
