"""Immutable Supervisor (never edited by agent) + isolated subprocess puppet execution."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sasori.core.state import atomic_write_json, read_json_safe

PROTECTED_PREFIXES = ("sasori/supervisor/", "sasori/supervisor\\")


def check_diff_allowlist(changed_files: list[str]) -> tuple[bool, list[str]]:
    """Reject any patch attempting to modify the immutable Supervisor."""
    violations = [
        path
        for path in changed_files
        if path.replace("\\", "/").lstrip("./").startswith("sasori/supervisor/")
        or path.replace("\\", "/").lstrip("./") == "sasori/supervisor"
    ]
    return (len(violations) == 0), violations


def run_puppet_subprocess(
    script_path: Path,
    payload: dict[str, object],
    *,
    timeout_s: float = 5.0,
) -> dict[str, object]:
    """Run a puppet skill strictly in a subprocess (`stdin` JSON -> `stdout` JSON)."""
    if not script_path.exists():
        return {"ok": False, "error": f"Puppet not found: {script_path}"}

    cmd = [sys.executable, str(script_path)] if script_path.suffix == ".py" else [str(script_path)]
    try:
        proc = subprocess.run(
            cmd,
            input=json.dumps(payload, ensure_ascii=False),
            text=True,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Puppet timed out after {timeout_s}s"}
    except OSError as exc:
        return {"ok": False, "error": f"Puppet exec error: {exc}"}

    if proc.returncode != 0:
        return {
            "ok": False,
            "error": f"Puppet exited with rc={proc.returncode}",
            "stderr": proc.stderr[-500:],
        }

    try:
        out = json.loads(proc.stdout.strip() or "{}")
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"Puppet returned invalid JSON: {exc}"}

    if not isinstance(out, dict):
        return {"ok": False, "error": "Puppet stdout must be a JSON object"}
    return {"ok": True, **out}


def default_instance_canary(instance_dir: Path) -> bool:
    """Verify instance SQLite integrity + core JSON readability after swap."""
    db_path = instance_dir / "memory.sqlite"
    if db_path.exists():
        try:
            conn = sqlite3.connect(str(db_path), timeout=2.0)
            try:
                res = conn.execute("PRAGMA integrity_check").fetchone()
                if not res or res[0] != "ok":
                    return False
                conn.execute("SELECT COUNT(*) FROM episodes").fetchone()
            finally:
                conn.close()
        except sqlite3.Error:
            return False

    for name in ("identity.json", "intents.json", "budget.json"):
        p = instance_dir / name
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    return False
            except (json.JSONDecodeError, OSError):
                return False
    return True


def _atomic_symlink(target: Path, link_path: Path) -> None:
    tmp_link = link_path.with_name(f".{link_path.name}.{os.getpid()}.lnk")
    if tmp_link.exists() or tmp_link.is_symlink():
        tmp_link.unlink()
    tmp_link.symlink_to(target)
    os.replace(tmp_link, link_path)


def _kill_process_group(proc: subprocess.Popen[bytes] | subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=1.5)


@dataclass
class DeployResult:
    ok: bool
    release_id: str
    rolled_back: bool
    reason: str
    elapsed_ms: float


class Supervisor:
    """External release manager with lockfile, snapshots, 2-phase healthcheck, and rollback."""

    def __init__(self, runtime_root: Path, instance_dir: Path) -> None:
        self.runtime_root = runtime_root
        self.instance_dir = instance_dir
        self.runtime_root.mkdir(parents=True, exist_ok=True)
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self._lock_fh = None

    @property
    def lock_path(self) -> Path:
        return self.runtime_root / "supervisor.lock"

    @property
    def current_link(self) -> Path:
        return self.runtime_root / "current"

    @property
    def previous_link(self) -> Path:
        return self.runtime_root / "previous"

    @property
    def refused_path(self) -> Path:
        return self.runtime_root / "refused_commits.json"

    @property
    def snapshots_dir(self) -> Path:
        return self.runtime_root / "snapshots"

    def acquire_lock(self) -> None:
        fh = self.lock_path.open("w", encoding="utf-8")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            fh.close()
            raise RuntimeError("Another Supervisor instance already holds supervisor.lock") from exc
        fh.write(str(os.getpid()))
        fh.flush()
        self._lock_fh = fh

    def release_lock(self) -> None:
        if self._lock_fh is not None:
            try:
                fcntl.flock(self._lock_fh.fileno(), fcntl.LOCK_UN)
            finally:
                self._lock_fh.close()
                self._lock_fh = None

    def refused_releases(self) -> dict[str, str]:
        raw = read_json_safe(self.refused_path, {"refused": {}})
        refused = raw.get("refused")
        if not isinstance(refused, dict):
            return {}
        return {str(k): str(v) for k, v in refused.items()}

    def is_refused(self, release_id: str) -> bool:
        return release_id in self.refused_releases()

    def record_refused(self, release_id: str, reason: str) -> None:
        refused = self.refused_releases()
        refused[release_id] = reason
        atomic_write_json(self.refused_path, {"refused": refused})

    def snapshot_instance(self, tag: str) -> Path:
        dest = self.snapshots_dir / tag
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True, exist_ok=True)

        db_src = self.instance_dir / "memory.sqlite"
        if db_src.exists():
            src_conn = sqlite3.connect(str(db_src), timeout=5.0)
            dst_conn = sqlite3.connect(str(dest / "memory.sqlite"))
            try:
                src_conn.backup(dst_conn)
                dst_conn.commit()
            finally:
                dst_conn.close()
                src_conn.close()

        for fname in ("identity.json", "intents.json", "budget.json", "chronicle.jsonl"):
            fpath = self.instance_dir / fname
            if fpath.exists():
                shutil.copy2(fpath, dest / fname)
        return dest

    def restore_instance(self, snapshot_dir: Path) -> None:
        self.instance_dir.mkdir(parents=True, exist_ok=True)
        for sidecar in ("memory.sqlite-wal", "memory.sqlite-shm"):
            sc = self.instance_dir / sidecar
            if sc.exists():
                sc.unlink()

        snap_db = snapshot_dir / "memory.sqlite"
        if snap_db.exists():
            shutil.copy2(snap_db, self.instance_dir / "memory.sqlite")

        for fname in ("identity.json", "intents.json", "budget.json", "chronicle.jsonl"):
            src = snapshot_dir / fname
            if src.exists():
                shutil.copy2(src, self.instance_dir / fname)

    def deploy_release(
        self,
        release_id: str,
        release_dir: Path,
        worker_cmd: list[str],
        *,
        validator_cmd: list[str] | None = None,
        readiness_file: Path | None = None,
        health_timeout_s: float = 3.0,
        soak_s: float = 0.3,
        canary_fn: Callable[[Path], bool] | None = None,
    ) -> DeployResult:
        """Independently validate, snapshot instance, swap symlink, and run 2-phase gate."""
        t0 = time.monotonic()

        def elapsed() -> float:
            return round((time.monotonic() - t0) * 1000.0, 1)

        if self.is_refused(release_id):
            return DeployResult(
                ok=False,
                release_id=release_id,
                rolled_back=False,
                reason="Release previously refused by circuit-breaker",
                elapsed_ms=elapsed(),
            )

        if validator_cmd is not None:
            val = subprocess.run(
                validator_cmd,
                cwd=str(release_dir),
                capture_output=True,
                text=True,
                timeout=30.0,
                check=False,
            )
            if val.returncode != 0:
                reason = f"Independent validator failed (rc={val.returncode})"
                self.record_refused(release_id, reason)
                return DeployResult(
                    ok=False,
                    release_id=release_id,
                    rolled_back=False,
                    reason=reason,
                    elapsed_ms=elapsed(),
                )

        snap_dir = self.snapshot_instance(f"pre-{release_id}")
        old_current: Path | None = None
        if self.current_link.is_symlink():
            old_current = Path(os.readlink(self.current_link))
            _atomic_symlink(old_current, self.previous_link)

        _atomic_symlink(release_dir, self.current_link)

        if readiness_file is not None and readiness_file.exists():
            readiness_file.unlink()

        env = dict(os.environ)
        env["SASORI_PARENT_PID"] = str(os.getpid())
        env["SASORI_INSTANCE_DIR"] = str(self.instance_dir)
        env["SASORI_RELEASE_DIR"] = str(release_dir)

        proc = subprocess.Popen(
            worker_cmd,
            cwd=str(release_dir),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

        rollback_reason: str | None = None
        try:
            # Phase 1: Readiness
            deadline = time.monotonic() + health_timeout_s
            ready = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    rollback_reason = f"Crash on boot (rc={proc.returncode})"
                    break
                if readiness_file is None or readiness_file.exists():
                    ready = True
                    break
                time.sleep(0.05)

            if rollback_reason is None and not ready:
                rollback_reason = f"Readiness timeout after {health_timeout_s}s"

            # Phase 2: Soak + Canary
            if rollback_reason is None:
                soak_end = time.monotonic() + soak_s
                while time.monotonic() < soak_end:
                    if proc.poll() is not None:
                        rollback_reason = f"Crash during soak (rc={proc.returncode})"
                        break
                    time.sleep(0.05)

            if rollback_reason is None:
                checker = canary_fn or default_instance_canary
                if not checker(self.instance_dir):
                    rollback_reason = "Canary integrity/state check failed"
        finally:
            _kill_process_group(proc)

        if rollback_reason is not None:
            if old_current is not None:
                _atomic_symlink(old_current, self.current_link)
            elif self.current_link.is_symlink():
                self.current_link.unlink()
            self.restore_instance(snap_dir)
            self.record_refused(release_id, rollback_reason)
            return DeployResult(
                ok=False,
                release_id=release_id,
                rolled_back=True,
                reason=rollback_reason,
                elapsed_ms=elapsed(),
            )

        return DeployResult(
            ok=True,
            release_id=release_id,
            rolled_back=False,
            reason="Readiness, soak, and canary checks passed",
            elapsed_ms=elapsed(),
        )
