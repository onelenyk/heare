"""Local procedural Markdown skills under ``~/.heare/skills/[category/]<name>/SKILL.md``.

Completely isolated from body capabilities (``heare-bodies`` / ``read_body`` /
``delegate``). The system prompt receives only a compact ``name: description``
index (<= 256 chars); full skill bodies are loaded on demand via ``read``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from heare.reactive.tools.memory import scan_memory_threat
from heare.reactive.tools.spec import ToolContext, ToolSpec

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_VALID_ACTIONS = frozenset({"list", "read", "create", "update", "remove"})
_INDEX_LIMIT = 256


def _validate_slug(value: str, field: str) -> str:
    slug = value.strip().lower()
    if not _SLUG_RE.match(slug):
        raise ValueError(
            f"Invalid {field} '{value}': use lowercase letters, digits, '-' or '_'."
        )
    return slug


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


def _format_skill(name: str, description: str, body: str) -> str:
    desc = " ".join(description.split())
    return f"---\nname: {name}\ndescription: {desc}\n---\n\n{body.strip()}\n"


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


def list_skills(root: Path) -> list[dict[str, str]]:
    """Return sorted metadata dicts for all local ``SKILL.md`` files."""
    if not root.is_dir():
        return []
    found: list[dict[str, str]] = []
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
        meta, _body = _parse_frontmatter(raw)
        found.append(
            {
                "name": meta.get("name") or name,
                "category": category,
                "description": meta.get("description") or "",
            }
        )
    return found


def render_index(root: Path, *, max_chars: int = _INDEX_LIMIT) -> str:
    """Compact ``name: description`` index (<= 256 chars) for the system prompt."""
    skills = list_skills(root)
    if not skills:
        return ""
    lines: list[str] = []
    total = 0
    for item in skills:
        label = f"{item['category']}/{item['name']}" if item["category"] else item["name"]
        desc = " ".join(item["description"].split())
        line = f"{label}: {desc}" if desc else label
        needed = len(line) + (1 if lines else 0)
        if total + needed > max_chars:
            if not lines:
                lines.append(line[: max(max_chars - 1, 1)].rstrip() + "…")
            break
        lines.append(line)
        total += needed
    return "\n".join(lines)


def _find_existing(root: Path, name: str, category: str = "") -> Path | None:
    if category.strip():
        p = _skill_path(root, name, category)
        return p if p.is_file() else None
    direct = _skill_path(root, name)
    if direct.is_file():
        return direct
    if root.is_dir():
        for candidate in sorted(root.glob(f"*/{_validate_slug(name, 'name')}/SKILL.md")):
            if candidate.is_file():
                return candidate
    return None


async def run(root: Path, arguments: dict[str, Any]) -> str:
    """Execute ``skills`` tool action over ``root``."""
    action = str(arguments.get("action") or "list").strip().lower()
    if action not in _VALID_ACTIONS:
        return json.dumps(
            {"ok": False, "error": f"Invalid action '{action}'. Use list, read, create, update, or remove."},
            ensure_ascii=False,
        )

    if action == "list":
        return json.dumps({"ok": True, "skills": list_skills(root)}, ensure_ascii=False)

    name = str(arguments.get("name") or "").strip()
    category = str(arguments.get("category") or "").strip()
    if not name:
        return json.dumps({"ok": False, "error": "Missing required 'name'."}, ensure_ascii=False)

    try:
        if action == "read":
            path = _find_existing(root, name, category)
            if path is None:
                return json.dumps({"ok": False, "error": f"Skill '{name}' not found."}, ensure_ascii=False)
            raw = path.read_text(encoding="utf-8")
            meta, body = _parse_frontmatter(raw)
            return json.dumps(
                {
                    "ok": True,
                    "name": meta.get("name") or name,
                    "description": meta.get("description") or "",
                    "content": body,
                },
                ensure_ascii=False,
            )

        if action == "remove":
            path = _find_existing(root, name, category)
            if path is None:
                return json.dumps({"ok": False, "error": f"Skill '{name}' not found."}, ensure_ascii=False)
            shutil.rmtree(path.parent)
            return json.dumps({"ok": True, "status": "removed", "name": name}, ensure_ascii=False)

        description = str(arguments.get("description") or "").strip()
        content = str(arguments.get("content") or "").strip()
        if not content:
            return json.dumps({"ok": False, "error": "Missing required 'content'."}, ensure_ascii=False)
        for field_val in (description, content):
            threat = scan_memory_threat(field_val)
            if threat is not None:
                return json.dumps(
                    {"ok": False, "error": f"Rejected unsafe skill content ({threat})."},
                    ensure_ascii=False,
                )

        target = _skill_path(root, name, category)
        if action == "create" and target.is_file():
            return json.dumps(
                {"ok": False, "error": f"Skill '{name}' already exists; use action='update'."},
                ensure_ascii=False,
            )
        if action == "update":
            existing = _find_existing(root, name, category)
            if existing is None:
                return json.dumps(
                    {"ok": False, "error": f"Skill '{name}' does not exist; use action='create'."},
                    ensure_ascii=False,
                )
            target = existing
            if not description:
                old_meta, _ = _parse_frontmatter(existing.read_text(encoding="utf-8"))
                description = old_meta.get("description", "")

        _atomic_write(target, _format_skill(name.strip().lower(), description, content))
        return json.dumps({"ok": True, "status": action + "d", "name": name.strip().lower()}, ensure_ascii=False)
    except ValueError as exc:
        return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)


async def _run_tool(arguments: dict[str, Any], ctx: ToolContext) -> str:
    assert ctx.skills_dir is not None
    return await run(ctx.skills_dir, arguments)


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="skills",
        description=(
            "Manage local procedural Markdown skills stored on disk (separate "
            "from hardware bodies). List, read full instructions, create, "
            "update, or remove a skill."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "read", "create", "update", "remove"],
                    "description": "Skill operation.",
                },
                "name": {"type": "string", "description": "Skill slug name."},
                "category": {"type": "string", "description": "Optional category folder."},
                "description": {"type": "string", "description": "Short one-line description."},
                "content": {"type": "string", "description": "Markdown instructions body."},
            },
            "required": ["action"],
        },
        run=_run_tool,
        toolsets=frozenset({"voice", "research"}),
        enabled=lambda ctx: ctx.skills_dir is not None,
    ),
)
