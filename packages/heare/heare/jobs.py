"""Scheduled jobs: store, schedule parser, and 3-mode Hermes-style scheduler."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import signal
import tempfile
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

logger = logging.getLogger("heare.jobs")

DeliverMode = Literal["silent", "chat", "voice"]

_EVERY_RE = re.compile(r"^every\s+(\d+)\s*([smhd])$", re.IGNORECASE)
_AT_RE = re.compile(r"^at\s+(.+)$", re.IGNORECASE)
_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_CRON_BOUNDS: tuple[tuple[int, int], ...] = (
    (0, 59),  # minute
    (0, 23),  # hour
    (1, 31),  # day of month
    (1, 12),  # month
    (0, 7),   # day of week (0 and 7 are Sunday)
)


@dataclass
class Job:
    """A persisted scheduled job."""

    id: str
    name: str
    schedule: str
    prompt: str
    skills: list[str] = field(default_factory=list)
    script: str = ""
    no_agent: bool = False
    deliver: DeliverMode = "chat"
    toolset: str = "research"
    repeat_left: int | None = None
    enabled: bool = True
    next_run_at: float | None = None
    last_run_at: float | None = None
    last_status: str = ""
    last_error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Job:
        deliver = str(data.get("deliver") or "chat")
        if deliver not in ("silent", "chat", "voice"):
            deliver = "chat"
        return cls(
            id=str(data["id"]),
            name=str(data.get("name") or ""),
            schedule=str(data["schedule"]),
            prompt=str(data.get("prompt") or ""),
            skills=[str(s) for s in (data.get("skills") or [])],
            script=str(data.get("script") or ""),
            no_agent=bool(data.get("no_agent", False)),
            deliver=deliver,  # type: ignore[arg-type]
            toolset=str(data.get("toolset") or "research"),
            repeat_left=(
                int(data["repeat_left"])
                if data.get("repeat_left") is not None
                else None
            ),
            enabled=bool(data.get("enabled", True)),
            next_run_at=(
                float(data["next_run_at"])
                if data.get("next_run_at") is not None
                else None
            ),
            last_run_at=(
                float(data["last_run_at"])
                if data.get("last_run_at") is not None
                else None
            ),
            last_status=str(data.get("last_status") or ""),
            last_error=str(data.get("last_error") or ""),
        )


@dataclass(frozen=True)
class ParsedSchedule:
    """Validated schedule representation."""

    kind: Literal["at_iso", "at_hhmm", "every", "cron"]
    at_timestamp: float | None = None
    hhmm: tuple[int, int, int] | None = None
    interval_s: int | None = None
    cron_fields: tuple[frozenset[int], ...] | None = None
    dom_any: bool = False
    dow_any: bool = False


def _parse_cron_field(token: str, lo: int, hi: int, *, is_dow: bool = False) -> frozenset[int]:
    values: set[int] = set()
    for part in token.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"Empty cron segment in '{token}'")
        if "/" in part:
            base, step_str = part.split("/", 1)
            if not step_str.isdigit() or int(step_str) <= 0:
                raise ValueError(f"Invalid cron step '{part}'")
            step = int(step_str)
        else:
            base, step = part, 1

        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a_str, b_str = base.split("-", 1)
            if not a_str.isdigit() or not b_str.isdigit():
                raise ValueError(f"Invalid cron range '{part}'")
            start, end = int(a_str), int(b_str)
            if start > end or start < lo or end > hi:
                raise ValueError(f"Cron range out of bounds '{part}'")
        else:
            if not base.isdigit():
                raise ValueError(f"Invalid cron value '{part}'")
            val = int(base)
            if val < lo or val > hi:
                raise ValueError(f"Cron value out of bounds '{part}'")
            start, end = val, (hi if "/" in part else val)

        for v in range(start, end + 1, step):
            values.add(0 if (is_dow and v == 7) else v)
    return frozenset(values)


def _local_timestamp(dt: datetime) -> float:
    if dt.tzinfo is None:
        return time.mktime(dt.timetuple()) + dt.microsecond / 1_000_000
    return dt.timestamp()


def parse_schedule(expr: str, now: float | None = None) -> ParsedSchedule:
    """Validate and parse ``at ...``, ``every ...``, or 5-field cron expression."""
    raw = expr.strip()
    if not raw:
        raise ValueError("Empty schedule expression")

    if m := _EVERY_RE.match(raw):
        amount = int(m.group(1))
        unit = m.group(2).lower()
        if amount <= 0:
            raise ValueError("Interval for 'every' must be positive")
        return ParsedSchedule(kind="every", interval_s=amount * _UNIT_SECONDS[unit])

    if m := _AT_RE.match(raw):
        target = m.group(1).strip()
        if hm := _HHMM_RE.match(target):
            hh, mm, ss = int(hm.group(1)), int(hm.group(2)), int(hm.group(3) or 0)
            if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
                raise ValueError(f"Invalid time '{target}'")
            return ParsedSchedule(kind="at_hhmm", hhmm=(hh, mm, ss))
        try:
            dt = datetime.fromisoformat(target)
        except ValueError as exc:
            raise ValueError(f"Invalid 'at' timestamp '{target}'") from exc
        return ParsedSchedule(kind="at_iso", at_timestamp=_local_timestamp(dt))

    parts = raw.split()
    if len(parts) != 5:
        raise ValueError(
            f"Invalid schedule '{expr}': expected 'at ...', 'every ...', or 5-field cron"
        )
    fields = tuple(
        _parse_cron_field(tok, lo, hi, is_dow=(idx == 4))
        for idx, (tok, (lo, hi)) in enumerate(zip(parts, _CRON_BOUNDS, strict=True))
    )
    return ParsedSchedule(
        kind="cron",
        cron_fields=fields,
        dom_any=(parts[2].strip() == "*"),
        dow_any=(parts[4].strip() == "*"),
    )


def _cron_day_matches(dt: datetime, parsed: ParsedSchedule) -> bool:
    assert parsed.cron_fields is not None
    dom_set, dow_set = parsed.cron_fields[2], parsed.cron_fields[4]
    cron_dow = (dt.weekday() + 1) % 7  # Sunday=0 .. Saturday=6
    dom_ok = dt.day in dom_set
    dow_ok = cron_dow in dow_set
    if parsed.dom_any and parsed.dow_any:
        return True
    if parsed.dom_any:
        return dow_ok
    if parsed.dow_any:
        return dom_ok
    return dom_ok or dow_ok


def compute_next_run(expr: str, after: float | None = None) -> float | None:
    """Return the next run timestamp strictly after ``after``, or ``None``."""
    ref = time.time() if after is None else after
    parsed = parse_schedule(expr, now=ref)

    if parsed.kind == "every":
        assert parsed.interval_s is not None
        return ref + parsed.interval_s

    if parsed.kind == "at_iso":
        assert parsed.at_timestamp is not None
        return parsed.at_timestamp if parsed.at_timestamp > ref else None

    if parsed.kind == "at_hhmm":
        assert parsed.hhmm is not None
        hh, mm, ss = parsed.hhmm
        base = datetime.fromtimestamp(ref)
        candidate = base.replace(hour=hh, minute=mm, second=ss, microsecond=0)
        ts = _local_timestamp(candidate)
        if ts <= ref:
            candidate = candidate + timedelta(days=1)
            ts = _local_timestamp(candidate)
        return ts

    # 5-field cron
    assert parsed.cron_fields is not None
    mins, hours, _, months, _ = parsed.cron_fields
    dt = datetime.fromtimestamp(ref).replace(second=0, microsecond=0) + timedelta(minutes=1)
    limit = dt + timedelta(days=366 * 4)
    while dt < limit:
        if dt.month not in months:
            next_month = dt.month + 1
            next_year = dt.year + (1 if next_month > 12 else 0)
            next_month = 1 if next_month > 12 else next_month
            dt = dt.replace(year=next_year, month=next_month, day=1, hour=0, minute=0)
            continue
        if not _cron_day_matches(dt, parsed):
            dt = (dt + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if dt.hour not in hours:
            later_hours = [h for h in hours if h > dt.hour]
            if later_hours:
                dt = dt.replace(hour=min(later_hours), minute=0)
            else:
                dt = (dt + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if dt.minute not in mins:
            later_mins = [m for m in mins if m > dt.minute]
            if later_mins:
                dt = dt.replace(minute=min(later_mins))
            else:
                dt = dt.replace(minute=0) + timedelta(hours=1)
            continue
        return _local_timestamp(dt)
    return None


class JobStore:
    """Atomic JSON-backed store of ``Job`` definitions and run state."""

    def __init__(
        self,
        path: Path,
        *,
        now: Callable[[], float] = time.time,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.path = Path(path)
        self._now = now
        self._on_change = on_change
        self._jobs: dict[str, Job] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        import json

        try:
            raw = self.path.read_text(encoding="utf-8").strip()
            if not raw:
                return
            items = json.loads(raw)
            if not isinstance(items, list):
                raise ValueError("jobs.json root must be a list")
            loaded: dict[str, Job] = {}
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError("job entry must be an object")
                job = Job.from_dict(item)
                loaded[job.id] = job
            self._jobs = loaded
        except (OSError, ValueError, TypeError, KeyError) as exc:
            logger.warning("Failed to load %s (%s); starting with empty job store", self.path, exc)
            self._jobs = {}

    def save(self) -> None:
        import json

        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            [job.to_dict() for job in self._jobs.values()],
            indent=2,
            ensure_ascii=False,
        )
        fd, tmp_name = tempfile.mkstemp(
            dir=self.path.parent, prefix=f".{self.path.name}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
        if self._on_change is not None:
            self._on_change()

    def list(self) -> list[Job]:
        return list(self._jobs.values())

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def create(
        self,
        job: Job | None = None,
        *,
        id: str | None = None,
        name: str = "",
        schedule: str = "",
        prompt: str = "",
        skills: list[str] | None = None,
        script: str = "",
        no_agent: bool = False,
        deliver: DeliverMode = "chat",
        toolset: str = "research",
        repeat_left: int | None = None,
        enabled: bool = True,
    ) -> Job:
        if job is None:
            jid = id or uuid.uuid4().hex[:8]
            job = Job(
                id=jid,
                name=name or jid,
                schedule=schedule,
                prompt=prompt,
                skills=list(skills or []),
                script=script,
                no_agent=no_agent,
                deliver=deliver,
                toolset=toolset,
                repeat_left=repeat_left,
                enabled=enabled,
            )
        if job.id in self._jobs:
            raise ValueError(f"Job '{job.id}' already exists")
        if job.deliver not in ("silent", "chat", "voice"):
            raise ValueError(f"Invalid deliver mode '{job.deliver}'")
        parse_schedule(job.schedule, now=self._now())
        if job.enabled and job.next_run_at is None:
            nxt = compute_next_run(job.schedule, after=self._now())
            if nxt is None:
                raise ValueError("Schedule time is in the past")
            job.next_run_at = nxt
        self._jobs[job.id] = job
        self.save()
        return job

    def update(self, job_id: str, **fields: Any) -> Job | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        allowed = {
            "name", "schedule", "prompt", "skills", "script",
            "no_agent", "deliver", "toolset", "repeat_left", "enabled",
        }
        for key in fields:
            if key not in allowed:
                raise ValueError(f"Cannot update field '{key}'")
        if "deliver" in fields and str(fields["deliver"]) not in ("silent", "chat", "voice"):
            raise ValueError(f"Invalid deliver mode '{fields['deliver']}'")

        now_ts = self._now()
        new_schedule = str(fields["schedule"]) if "schedule" in fields else job.schedule
        if "schedule" in fields:
            parse_schedule(new_schedule, now=now_ts)
        new_enabled = bool(fields["enabled"]) if "enabled" in fields else job.enabled
        need_recompute = (
            ("schedule" in fields and new_enabled)
            or (fields.get("enabled") is True and (not job.enabled or job.next_run_at is None))
        )
        new_next: float | None = job.next_run_at
        if need_recompute:
            new_next = compute_next_run(new_schedule, after=now_ts)
            if new_next is None:
                raise ValueError("Schedule time is in the past")

        for key, value in fields.items():
            if key == "schedule":
                job.schedule = str(value)
            elif key == "skills":
                job.skills = [str(s) for s in (value or [])]
            elif key == "enabled":
                job.enabled = bool(value)
            else:
                setattr(job, key, value)
        if need_recompute:
            job.next_run_at = new_next
        self.save()
        return job

    def pause(self, job_id: str) -> Job | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        job.enabled = False
        self.save()
        return job

    def resume(self, job_id: str) -> Job | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        nxt = compute_next_run(job.schedule, after=self._now())
        if nxt is None:
            raise ValueError("Schedule time is in the past")
        job.enabled = True
        job.next_run_at = nxt
        self.save()
        return job

    def remove(self, job_id: str) -> bool:
        if job_id not in self._jobs:
            return False
        del self._jobs[job_id]
        self.save()
        return True


def _strip_frontmatter(text: str) -> str:
    if not text.startswith("---\n"):
        return text.strip()
    end = text.find("\n---\n", 4)
    if end == -1:
        return text.strip()
    return text[end + 5 :].strip()


def _load_skill_bodies(skills_dir: Path | None, names: list[str]) -> list[tuple[str, str]]:
    if skills_dir is None or not skills_dir.is_dir():
        return []
    loaded: list[tuple[str, str]] = []
    for raw in names:
        parts = [p.strip().lower() for p in raw.split("/") if p.strip()]
        if len(parts) == 1 and _SLUG_RE.match(parts[0]):
            direct = skills_dir / parts[0] / "SKILL.md"
            candidates = (
                [direct] if direct.is_file() else sorted(skills_dir.glob(f"*/{parts[0]}/SKILL.md"))
            )
        elif len(parts) == 2 and all(_SLUG_RE.match(p) for p in parts):
            candidates = [skills_dir / parts[0] / parts[1] / "SKILL.md"]
        else:
            continue
        for candidate in candidates:
            if candidate.is_file():
                body = _strip_frontmatter(candidate.read_text(encoding="utf-8"))
                if body:
                    loaded.append((raw, body))
                break
    return loaded


class JobScheduler:
    """Runs due jobs through 3 execution modes and delivers non-suppressed output."""

    def __init__(
        self,
        store: JobStore,
        skills_dir: Path | None = None,
        run_agent: Callable[..., Awaitable[str]] | None = None,
        deliver_fn: Callable[[Job, str], Awaitable[None]] | None = None,
        now: Callable[[], float] = time.time,
        interval: float = 15.0,
        script_timeout: float = 30.0,
    ) -> None:
        self.store = store
        self._skills_dir = Path(skills_dir) if skills_dir is not None else None
        self._run_agent = run_agent
        self._deliver_fn = deliver_fn
        self._now = now
        self._interval = interval
        self._script_timeout = script_timeout
        self._task: asyncio.Task[None] | None = None
        self._running: set[str] = set()

    async def _run_script(self, script: str) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_shell(
            script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(), timeout=self._script_timeout
            )
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise
        return (
            proc.returncode or 0,
            stdout_b.decode(errors="replace"),
            stderr_b.decode(errors="replace"),
        )

    def _build_agent_prompt(self, job: Job, script_stdout: str = "") -> str:
        sections = [job.prompt]
        if script_stdout:
            sections.append(f"[script output]\n{script_stdout}")
        for name, body in _load_skill_bodies(self._skills_dir, job.skills):
            sections.append(f"[skill: {name}]\n{body}")
        return "\n\n".join(s for s in sections if s)

    async def _maybe_deliver(self, job: Job, output: str) -> None:
        text = output.strip()
        if job.deliver == "silent" or not text or text == "NO_REPLY":
            return
        if self._deliver_fn is not None:
            await self._deliver_fn(job, text)

    async def run_job(self, job_id: str) -> Job | None:
        job = self.store.get(job_id)
        if job is None:
            return None
        if job_id in self._running:
            return job
        self._running.add(job_id)
        try:
            output = ""
            has_script = bool(job.script.strip())
            try:
                if job.no_agent:
                    if has_script:
                        rc, stdout, stderr = await self._run_script(job.script)
                        if rc != 0:
                            job.last_status = "error"
                            job.last_error = stderr.strip() or f"exit {rc}"
                        else:
                            output = stdout.strip()
                            job.last_status = "ok"
                            job.last_error = ""
                    else:
                        output = job.prompt
                        job.last_status = "ok"
                        job.last_error = ""
                elif has_script:
                    rc, stdout, stderr = await self._run_script(job.script)
                    if rc != 0:
                        job.last_status = "error"
                        job.last_error = (stderr.strip() or f"exit {rc}")[:300]
                    elif not stdout.strip():
                        job.last_status = "skipped"
                        job.last_error = ""
                    else:
                        if self._run_agent is None:
                            raise RuntimeError("No agent runner configured")
                        full_prompt = self._build_agent_prompt(job, stdout.strip())
                        output = await self._run_agent(full_prompt, toolset=job.toolset)
                        job.last_status = "ok"
                        job.last_error = ""
                else:
                    if self._run_agent is None:
                        raise RuntimeError("No agent runner configured")
                    full_prompt = self._build_agent_prompt(job)
                    output = await self._run_agent(full_prompt, toolset=job.toolset)
                    job.last_status = "ok"
                    job.last_error = ""
            except TimeoutError:
                job.last_status = "error"
                job.last_error = f"script timed out after {self._script_timeout}s"
            except Exception as exc:  # noqa: BLE001
                job.last_status = "error"
                job.last_error = str(exc)

            if job.last_status == "ok":
                await self._maybe_deliver(job, output)

            now_ts = self._now()
            job.last_run_at = now_ts
            if job.repeat_left is not None:
                job.repeat_left = max(0, job.repeat_left - 1)
                if job.repeat_left == 0:
                    job.enabled = False
            if job.enabled:
                job.next_run_at = compute_next_run(job.schedule, after=now_ts)
                if job.next_run_at is None:
                    job.enabled = False
            else:
                job.next_run_at = None
            self.store.save()
            return job
        finally:
            self._running.discard(job_id)

    async def tick(self) -> list[str]:
        now_ts = self._now()
        due = [
            job.id
            for job in self.store.list()
            if job.enabled
            and job.next_run_at is not None
            and job.next_run_at <= now_ts
            and job.id not in self._running
        ]
        for job_id in due:
            await self.run_job(job_id)
        return due

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("job scheduler tick failed")

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        self._task = None
