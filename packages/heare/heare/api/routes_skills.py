"""Local procedural Markdown skills routes for ``heare.api``."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aiohttp import web

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_TRUTHY_VALUES = frozenset({"true", "1", "yes"})


def _validate_slug(value: str, field: str) -> str:
    slug = value.strip().lower()
    if not _SLUG_RE.match(slug):
        raise ValueError(f"Invalid {field} '{value}': use lowercase letters, digits, '-' or '_'.")
    return slug


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    text = raw.lstrip("\ufeff")
    if not text.startswith("---\n"):
        return {}, text.strip()
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}, text.strip()
    header = text[4:end]
    body = text[end + 5 :].strip()
    meta: dict[str, str] = {}
    for line in header.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, body


def _skill_path(root: Path, name: str, category: str = "") -> Path:
    root_resolved = root.resolve()
    safe_name = _validate_slug(name, "name")
    if category.strip():
        safe_cat = _validate_slug(category, "category")
        target = (root_resolved / safe_cat / safe_name / "SKILL.md").resolve()
    else:
        target = (root_resolved / safe_name / "SKILL.md").resolve()
    if root_resolved not in target.parents:
        raise ValueError("Skill path escapes skills root.")
    return target


def _find_existing(root: Path, name: str, category: str = "") -> Path | None:
    if category.strip():
        p = _skill_path(root, name, category)
        return p if p.is_file() else None
    direct = _skill_path(root, name)
    if direct.is_file():
        return direct
    if root.is_dir():
        safe_name = _validate_slug(name, "name")
        for candidate in sorted(root.glob(f"*/{safe_name}/SKILL.md")):
            if candidate.is_file():
                return candidate
    return None


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".SKILL.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def list_local_skills(root: Path) -> list[dict[str, Any]]:
    """Return sorted local skills with metadata, lock state, and Markdown body."""
    if not root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for skill_file in sorted(root.rglob("SKILL.md")):
        try:
            rel = skill_file.relative_to(root)
        except ValueError:
            continue
        parts = rel.parts[:-1]
        if len(parts) == 1:
            category, name = "", parts[0]
        elif len(parts) == 2:
            category, name = parts[0], parts[1]
        else:
            continue
        try:
            raw = skill_file.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        meta, body = _parse_frontmatter(raw)
        locked = meta.get("locked", "").strip().lower() in _TRUTHY_VALUES
        found.append(
            {
                "name": meta.get("name") or name,
                "category": category,
                "description": meta.get("description") or "",
                "locked": locked,
                "body": body,
            }
        )
    return found


def _set_locked_frontmatter(raw: str, locked: bool) -> str:
    text = raw.lstrip("\ufeff")
    value = "true" if locked else "false"
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            header_lines = text[4:end].splitlines()
            rest = text[end + 5 :]
            out_lines: list[str] = []
            replaced = False
            for line in header_lines:
                if ":" in line and line.split(":", 1)[0].strip().lower() == "locked":
                    out_lines.append(f"locked: {value}")
                    replaced = True
                else:
                    out_lines.append(line)
            if not replaced:
                out_lines.append(f"locked: {value}")
            return "---\n" + "\n".join(out_lines) + "\n---\n" + rest
    return f"---\nlocked: {value}\n---\n\n{text.strip()}\n"


def _toggle_lock_sync(
    root: Path, name: str, category: str, locked: bool | None
) -> dict[str, Any] | None:
    path = _find_existing(root, name, category)
    if path is None:
        return None
    raw = path.read_text(encoding="utf-8")
    meta, _ = _parse_frontmatter(raw)
    current = meta.get("locked", "").strip().lower() in _TRUTHY_VALUES
    next_locked = (not current) if locked is None else bool(locked)
    _atomic_write(path, _set_locked_frontmatter(raw, next_locked))
    rel = path.resolve().relative_to(root.resolve())
    parts = rel.parts[:-1]
    resolved_cat = parts[0] if len(parts) == 2 else ""
    return {
        "ok": True,
        "name": meta.get("name") or path.parent.name,
        "category": resolved_cat,
        "locked": next_locked,
    }


def _remove_skill_sync(root: Path, name: str, category: str) -> dict[str, Any] | None:
    path = _find_existing(root, name, category)
    if path is None:
        return None
    root_resolved = root.resolve()
    skill_dir = path.parent.resolve()
    if root_resolved not in skill_dir.parents:
        raise ValueError("Skill path escapes skills root.")
    rel = path.resolve().relative_to(root_resolved)
    parts = rel.parts[:-1]
    resolved_cat = parts[0] if len(parts) == 2 else ""
    shutil.rmtree(skill_dir)
    return {
        "ok": True,
        "status": "removed",
        "name": path.parent.name,
        "category": resolved_cat,
    }


def register_local_skill_routes(
    app: web.Application,
    *,
    skills_dir: Path,
    read_body: Callable[[web.Request], Awaitable[dict]],
) -> None:
    """Attach local Markdown skill management routes."""

    async def skill_lock(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        data = await read_body(request)
        category = str(data.get("category") or "").strip()
        raw_locked = data.get("locked")
        if raw_locked is not None and not isinstance(raw_locked, bool):
            raise web.HTTPBadRequest(text="locked must be a boolean")
        try:
            result = await asyncio.to_thread(
                _toggle_lock_sync, skills_dir, name, category, raw_locked
            )
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from None
        if result is None:
            raise web.HTTPNotFound(text="no such skill")
        return web.json_response(result)

    async def skill_delete(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        category = str(request.query.get("category") or "").strip()
        try:
            result = await asyncio.to_thread(
                _remove_skill_sync, skills_dir, name, category
            )
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from None
        if result is None:
            raise web.HTTPNotFound(text="no such skill")
        return web.json_response(result)

    app.add_routes([
        web.post("/api/skills/{name}/lock", skill_lock),
        web.delete("/api/skills/{name}", skill_delete),
    ])
