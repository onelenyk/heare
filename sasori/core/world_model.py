"""Structured working world model and active intent tracking (Pure Core)."""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from sasori.core.ports import StateStorePort
from sasori.core.state import atomic_write_json, read_json_safe

_DEF_RE = re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+([a-zA-Z_][a-zA-Z0-9_]*)", re.MULTILINE)


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()[:16]


def _summarize_file(path: str, content: str) -> str:
    """Extract a compact deterministic 1-line summary of a workspace file."""
    symbols = _DEF_RE.findall(content)
    lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    if symbols:
        uniq: list[str] = []
        for sym in symbols:
            if sym not in uniq:
                uniq.append(sym)
            if len(uniq) >= 5:
                break
        return f"defines {', '.join(uniq)} ({len(lines)} lines)"
    if lines:
        first = lines[0][:80]
        return f"{first} ({len(lines)} lines)"
    return f"empty file ({path})"


@dataclass
class FileKnowledge:
    """Compact record of a file the agent has observed or modified."""

    path: str
    content_hash: str
    summary: str
    last_seen_tick: int = 0
    read_count: int = 1

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> FileKnowledge:
        raw_tick = data.get("last_seen_tick", 0)
        raw_reads = data.get("read_count", 1)
        return cls(
            path=str(data.get("path", "")).strip(),
            content_hash=str(data.get("content_hash", "")).strip(),
            summary=str(data.get("summary", "")).strip(),
            last_seen_tick=int(raw_tick) if isinstance(raw_tick, (int, float)) else 0,
            read_count=max(1, int(raw_reads) if isinstance(raw_reads, (int, float)) else 1),
        )


@dataclass
class ActiveIntent:
    """Short-horizon goal held across ticks so action selection stays coherent."""

    id: str
    desire_kind: str
    goal: str
    target: str = ""
    steps_taken: int = 0
    max_steps: int = 6
    status: str = "active"  # active | completed | abandoned

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ActiveIntent:
        raw_steps = data.get("steps_taken", 0)
        raw_max = data.get("max_steps", 6)
        status = str(data.get("status", "active"))
        if status not in ("active", "completed", "abandoned"):
            status = "active"
        return cls(
            id=str(data.get("id", f"intent_{int(time.time() * 1000) % 100000}")),
            desire_kind=str(data.get("desire_kind", "explore")),
            goal=str(data.get("goal", "")).strip(),
            target=str(data.get("target", "")).strip(),
            steps_taken=max(0, int(raw_steps) if isinstance(raw_steps, (int, float)) else 0),
            max_steps=max(1, int(raw_max) if isinstance(raw_max, (int, float)) else 6),
            status=status,
        )


class WorldKnowledge:
    """Persistent working world model: known files (with content hashes) and active intent."""

    def __init__(
        self,
        agent_id: str,
        path: Path,
        *,
        state_store: StateStorePort | None = None,
    ) -> None:
        self.agent_id = agent_id
        self.path = path
        self._state_store = state_store
        safe_id = re.sub(r"[^a-zA-Z0-9_.-]", "_", agent_id).strip("_") or "agent"
        self._store_key = f"world_model_{safe_id}.json"
        self.files: dict[str, FileKnowledge] = {}
        self.view_hashes: dict[str, str] = {}
        self.active_intent: ActiveIntent | None = None
        self._load()

    def _load(self) -> None:
        raw = (
            self._state_store.load_json(self._store_key, {})
            if self._state_store is not None
            else read_json_safe(self.path, {})
        )
        raw_files = raw.get("files")
        if isinstance(raw_files, dict):
            for key, item in raw_files.items():
                if isinstance(item, dict):
                    fk = FileKnowledge.from_dict(item)
                    if fk.path:
                        self.files[str(key)] = fk
        raw_views = raw.get("view_hashes")
        if isinstance(raw_views, dict):
            self.view_hashes = {
                str(k): str(v) for k, v in raw_views.items() if str(k).strip() and str(v).strip()
            }
        raw_intent = raw.get("active_intent")
        if isinstance(raw_intent, dict) and str(raw_intent.get("goal", "")).strip():
            self.active_intent = ActiveIntent.from_dict(raw_intent)

    def save(self) -> None:
        """Persist structured world knowledge and active intent."""
        data: dict[str, object] = {
            "agent_id": self.agent_id,
            "files": {k: v.to_dict() for k, v in self.files.items()},
            "view_hashes": dict(self.view_hashes),
            "active_intent": self.active_intent.to_dict() if self.active_intent else None,
        }
        if self._state_store is not None:
            self._state_store.save_json(self._store_key, data)
        else:
            atomic_write_json(self.path, data)

    def reset(self) -> None:
        """Clear all learned file knowledge and active intent."""
        self.files.clear()
        self.view_hashes.clear()
        self.active_intent = None
        self.save()

    def record_view_observation(self, view_key: str, content: str) -> bool:
        """Record a non-file view observation (e.g. inspect_habitat, list_files).

        Strips transient tick numbers so repeating identical environment snapshots
        returns False (no novelty) instead of inflating epistemic progress.
        """
        key = view_key.strip()
        if not key:
            return False
        normalized = re.sub(r"\btick=\d+", "tick=*", content.strip())
        digest = _content_hash(normalized)
        if self.view_hashes.get(key) == digest:
            return False
        self.view_hashes[key] = digest
        self.save()
        return True

    def record_file_observation(self, path: str, content: str, *, tick: int = 0) -> bool:
        """Record a read_file observation. Returns True iff file is new or changed (information gain)."""
        norm = path.strip().lstrip("/")
        if not norm:
            return False
        digest = _content_hash(content)
        summary = _summarize_file(norm, content)
        existing = self.files.get(norm)
        if existing is not None and existing.content_hash == digest:
            existing.last_seen_tick = max(existing.last_seen_tick, tick)
            existing.read_count += 1
            self.save()
            return False
        self.files[norm] = FileKnowledge(
            path=norm,
            content_hash=digest,
            summary=summary,
            last_seen_tick=tick,
            read_count=(existing.read_count + 1) if existing is not None else 1,
        )
        self.save()
        return True

    def record_file_mutation(self, path: str, content: str, *, tick: int = 0) -> None:
        """Update known hash and summary after write_file / write_patch."""
        norm = path.strip().lstrip("/")
        if not norm:
            return
        digest = _content_hash(content)
        summary = _summarize_file(norm, content)
        existing = self.files.get(norm)
        self.files[norm] = FileKnowledge(
            path=norm,
            content_hash=digest,
            summary=summary,
            last_seen_tick=tick,
            read_count=existing.read_count if existing is not None else 1,
        )
        self.save()

    def sync_intent(
        self,
        *,
        desire_kind: str,
        desire_label: str,
        active_job_id: str = "",
        active_job_title: str = "",
        available_job_id: str = "",
        will_mode: str = "",
        will_commitment: str = "",
        contract_learning_progress: float = 0.8,
    ) -> ActiveIntent:
        """Keep a coherent multi-step ActiveIntent aligned with agent's own Will and open work."""
        if active_job_id:
            goal = f"Complete and submit job '{active_job_id}' ({active_job_title or active_job_id})"
            if (
                self.active_intent is None
                or self.active_intent.status != "active"
                or self.active_intent.target != active_job_id
            ):
                self.active_intent = ActiveIntent(
                    id=f"intent_job_{active_job_id}",
                    desire_kind="master",
                    goal=goal,
                    target=active_job_id,
                    max_steps=8,
                )
                self.save()
            return self.active_intent

        # Respect the agent's own volitional commitment when set explicitly.
        if will_commitment.strip() and will_mode.strip():
            wm_upper = will_mode.strip().upper()
            if (
                self.active_intent is None
                or self.active_intent.status != "active"
                or self.active_intent.goal != will_commitment.strip()
            ):
                self.active_intent = ActiveIntent(
                    id=f"intent_will_{wm_upper.lower()}_{int(time.time() * 1000) % 100000}",
                    desire_kind=wm_upper.lower(),
                    goal=will_commitment.strip(),
                    target="",
                    max_steps=8,
                )
                self.save()
            return self.active_intent

        if (
            self.active_intent is not None
            and self.active_intent.status == "active"
            and self.active_intent.steps_taken < self.active_intent.max_steps
        ):
            # If previous intent was a job that is now finished, rotate.
            if not self.active_intent.id.startswith("intent_job_"):
                return self.active_intent
            self.active_intent.status = "completed"

        # Only suggest claiming a routine contract if it still offers real learning progress.
        if available_job_id and contract_learning_progress > 0.2:
            self.active_intent = ActiveIntent(
                id=f"intent_claim_{available_job_id}_{int(time.time() * 1000) % 100000}",
                desire_kind="master",
                goal=f"Claim and deliver available job '{available_job_id}'",
                target=available_job_id,
                max_steps=8,
            )
            self.save()
            return self.active_intent

        goal = desire_label.strip() or f"Pursue {desire_kind} goal with a concrete new artifact"
        self.active_intent = ActiveIntent(
            id=f"intent_{desire_kind}_{int(time.time() * 1000) % 100000}",
            desire_kind=desire_kind or "create",
            goal=goal,
            target="",
            max_steps=5,
        )
        self.save()
        return self.active_intent

    def record_intent_step(self, action: str, arg: str, ok: bool) -> None:
        """Advance active intent progress and mark completed when productive milestone lands."""
        if self.active_intent is None or self.active_intent.status != "active":
            return
        self.active_intent.steps_taken += 1
        kind = self.active_intent.desire_kind
        if ok and (
            (action == "submit_job" and self.active_intent.id.startswith("intent_job_"))
            or (kind == "create" and action in ("create_puppet", "write_file"))
            or (kind == "fix" and action in ("run_tests", "write_patch"))
        ):
            self.active_intent.status = "completed"
        if (
            self.active_intent.status == "active"
            and self.active_intent.steps_taken >= self.active_intent.max_steps
        ):
            self.active_intent.status = "abandoned"
        self.save()

    def prompt_summary(self, *, max_files: int = 12) -> str:
        """Compact English summary of known unchanged files and active intent for LLM prompt."""
        parts: list[str] = []
        if self.active_intent is not None and self.active_intent.status == "active":
            it = self.active_intent
            parts.append(
                f"Active intent ({it.desire_kind}, step {it.steps_taken}/{it.max_steps}): {it.goal}."
            )
        if self.files:
            ordered = sorted(
                self.files.values(),
                key=lambda f: f.last_seen_tick,
                reverse=True,
            )[:max_files]
            entries = [f"{fk.path} [{fk.summary}]" for fk in ordered]
            parts.append(
                "Known workspace files (already read; skip re-reading unless modified): "
                + "; ".join(entries)
            )
        return "\n".join(parts)

    def consolidation_summary(self) -> str:
        """Produce a compact factual summary suitable for sleep memory consolidation."""
        if not self.files:
            return "No workspace files mapped yet."
        names = ", ".join(sorted(self.files.keys())[:15])
        return f"Mapped {len(self.files)} workspace files: {names}."

    def snapshot(self) -> dict[str, object]:
        """Serialize world knowledge for API/UI inspection."""
        return {
            "known_files_count": len(self.files),
            "files": {k: v.to_dict() for k, v in sorted(self.files.items())},
            "active_intent": self.active_intent.to_dict() if self.active_intent else None,
        }
