"""Stdlib read-only HTTP server inspecting any Sasori `instance/` or `runs/<id>/` dir."""

from __future__ import annotations

import json
import sqlite3
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Sasori Microscope</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 20px; }
    .wrap { max-width: 1120px; margin: 0 auto; display: grid; gap: 16px; }
    .hdr { display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #334155; padding-bottom: 12px; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 16px; }
    .card { background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 14px; }
    h1 { font-size: 18px; margin: 0; }
    h2 { font-size: 13px; text-transform: uppercase; letter-spacing: 0.05em; color: #94a3b8; margin: 0 0 10px 0; }
    pre, code { font-family: ui-monospace, SFMono-Regular, monospace; font-size: 12px; }
    .item { background: #0f172a; border: 1px solid #334155; border-radius: 8px; padding: 8px 10px; margin-bottom: 8px; font-size: 12px; }
    .ok { color: #4ade80; }
    .bad { color: #f87171; }
    button { background: #3b82f6; color: white; border: none; border-radius: 8px; padding: 6px 12px; cursor: pointer; font-size: 12px; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="hdr">
      <div>
        <h1>Sasori Microscope <span id="target" style="color:#94a3b8;font-size:12px;"></span></h1>
      </div>
      <div style="display:flex;gap:8px;align-items:center;">
        <label style="font-size:12px;color:#94a3b8;"><input id="auto" type="checkbox" checked /> Auto (3s)</label>
        <button onclick="refresh()">Refresh</button>
      </div>
    </div>
    <div class="grid">
      <div class="card"><h2>Budget & Counts</h2><div id="counts"></div></div>
      <div class="card"><h2>Active Temporal Facts</h2><div id="facts"></div></div>
      <div class="card"><h2>Lessons Learned</h2><div id="lessons"></div></div>
      <div class="card"><h2>Puppets & Intents</h2><div id="puppets"></div></div>
    </div>
    <div class="card"><h2>Evals Scorecard</h2><div id="evals"></div></div>
    <div class="card"><h2>Chronicle Stream (Last 50)</h2><div id="chronicle"></div></div>
  </div>
  <script>
    async function refresh() {
      const r = await fetch('/api/snapshot');
      const d = await r.json();
      document.getElementById('target').textContent = d.instance_dir || '';
      const b = d.budget || {};
      const c = d.db_counts || {};
      document.getElementById('counts').innerHTML = `
        <div class="item">Spent: <b>$${(b.spent_total_usd ?? 0).toFixed(4)}</b> / $${(b.total_cap_usd ?? 0).toFixed(2)}</div>
        <div class="item">Episodes: <b>${c.episodes ?? 0}</b> · Active Facts: <b>${c.active_facts ?? 0}</b> · Lessons: <b>${c.lessons ?? 0}</b></div>
      `;
      const facts = Object.entries(d.active_facts || {});
      document.getElementById('facts').innerHTML = facts.length
        ? facts.map(([k, v]) => `<div class="item"><code>${k}</code>: <b>${v}</b></div>`).join('')
        : '<div class="item">No active facts yet.</div>';
      const lessons = d.lessons || [];
      document.getElementById('lessons').innerHTML = lessons.length
        ? lessons.map(l => `<div class="item"><code>${l.fault_class}</code>: ${l.lesson_text}</div>`).join('')
        : '<div class="item">No lessons yet.</div>';
      const puppets = d.puppets || [];
      const intents = (d.intents || []).map(i => `<div class="item">[${i.status}] ${i.goal}</div>`).join('');
      document.getElementById('puppets').innerHTML =
        `<div class="item">Puppets: ${puppets.length ? puppets.join(', ') : '(none)'}</div>` + intents;
      const evals = (d.scorecard && d.scorecard.evals) || [];
      document.getElementById('evals').innerHTML = evals.length
        ? evals.map(e => `<div class="item"><span class="${e.passed ? 'ok' : 'bad'}">${e.passed ? 'PASS' : 'FAIL'}</span> · <b>${e.name}</b><br/><code>${JSON.stringify(e.metrics)}</code></div>`).join('')
        : '<div class="item">No scorecard.json found.</div>';
      const chron = d.chronicle || [];
      document.getElementById('chronicle').innerHTML = chron.slice().reverse().map(x => `<div class="item"><code>${x.kind}</code> · ${JSON.stringify(x)}</div>`).join('');
    }
    refresh();
    setInterval(() => { if (document.getElementById('auto').checked) refresh(); }, 3000);
  </script>
</body>
</html>
"""


def _read_json(path: Path, default: object) -> object:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def _resolve_dirs(target_dir: Path) -> tuple[Path, Path]:
    """Accept either a sandbox run dir (with instance/ + scorecard.json) or an instance dir."""
    if (target_dir / "instance").is_dir():
        return target_dir / "instance", target_dir
    return target_dir, target_dir


def build_snapshot(target_dir: Path) -> dict[str, object]:
    """Collect a strictly read-only snapshot of an instance or sandbox run."""
    instance_dir, run_dir = _resolve_dirs(target_dir)
    db_path = instance_dir / "memory.sqlite"

    db_counts: dict[str, int] = {"episodes": 0, "active_facts": 0, "lessons": 0}
    active_facts: dict[str, str] = {}
    lessons: list[dict[str, str]] = []

    if db_path.exists():
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA busy_timeout=2000")
            db_counts["episodes"] = int(conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0])
            db_counts["active_facts"] = int(
                conn.execute("SELECT COUNT(*) FROM facts WHERE valid_to IS NULL").fetchone()[0]
            )
            db_counts["lessons"] = int(conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0])
            for pred, val in conn.execute(
                "SELECT predicate, value FROM facts WHERE valid_to IS NULL ORDER BY valid_from ASC"
            ).fetchall():
                active_facts[str(pred)] = str(val)
            for fcls, ltxt in conn.execute(
                "SELECT fault_class, lesson_text FROM lessons ORDER BY id DESC LIMIT 20"
            ).fetchall():
                lessons.append({"fault_class": str(fcls), "lesson_text": str(ltxt)})
        finally:
            conn.close()

    chronicle_path = instance_dir / "chronicle.jsonl"
    chronicle: list[dict[str, object]] = []
    if chronicle_path.exists():
        lines = chronicle_path.read_text(encoding="utf-8", errors="replace").splitlines()[-50:]
        for line in lines:
            if line.strip():
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, dict):
                        chronicle.append(parsed)
                except json.JSONDecodeError:
                    continue

    puppets_dir = instance_dir / "puppets"
    puppets = (
        sorted(p.name for p in puppets_dir.iterdir() if p.is_file())
        if puppets_dir.is_dir()
        else []
    )
    intents_raw = _read_json(instance_dir / "intents.json", {"intents": []})
    intents = intents_raw.get("intents", []) if isinstance(intents_raw, dict) else []

    return {
        "instance_dir": str(instance_dir),
        "db_counts": db_counts,
        "active_facts": active_facts,
        "lessons": lessons,
        "budget": _read_json(instance_dir / "budget.json", {}),
        "intents": intents,
        "puppets": puppets,
        "chronicle": chronicle,
        "scorecard": _read_json(run_dir / "scorecard.json", {}),
    }


def create_microscope_server(
    target_dir: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8790,
) -> ThreadingHTTPServer:
    """Create a read-only HTTP server inspecting target_dir."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.startswith("/api/snapshot"):
                body = json.dumps(build_snapshot(target_dir), ensure_ascii=False).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/" or self.path.startswith("/?"):
                body = DASHBOARD_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            self.send_response(HTTPStatus.NOT_FOUND)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    return ThreadingHTTPServer((host, port), Handler)
