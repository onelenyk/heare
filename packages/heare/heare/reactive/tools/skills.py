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
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from heare.reactive.tools.memory import scan_memory_threat
from heare.reactive.tools.spec import ToolContext, ToolSpec

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_VALID_ACTIONS = frozenset(
    {"list", "read", "create", "patch", "update", "remove", "write_file", "remove_file"}
)
ALLOWED_SUBDIRS = frozenset({"references", "templates", "scripts", "assets"})
MAX_SKILL_FILE_BYTES = 1_048_576
_INDEX_LIMIT = 256
_TRUTHY_VALUES = frozenset({"true", "1", "yes"})

_in_background_review: ContextVar[bool] = ContextVar("heare_skills_background_review", default=False)
_background_review_read_paths: ContextVar[set[str] | None] = ContextVar(
    "heare_skills_background_review_read_paths", default=None
)


@contextmanager
def background_review_context() -> Iterator[None]:
    """Activate background-review write guards for the current context."""
    token_bg = _in_background_review.set(True)
    token_reads = _background_review_read_paths.set(set())
    try:
        yield
    finally:
        _background_review_read_paths.reset(token_reads)
        _in_background_review.reset(token_bg)


def is_background_review() -> bool:
    """Return True when executing inside ``background_review_context()``."""
    return bool(_in_background_review.get())


def _mark_read(path: Path) -> None:
    if not is_background_review():
        return
    reads = _background_review_read_paths.get()
    if reads is None:
        reads = set()
        _background_review_read_paths.set(reads)
    reads.add(str(path.resolve()))


def _has_read(path: Path) -> bool:
    reads = _background_review_read_paths.get()
    return reads is not None and str(path.resolve()) in reads


def _check_read_before_write(name: str, target: Path, action: str, label: str) -> str | None:
    if is_background_review() and not _has_read(target):
        return (
            f"Read before write: call read on '{label}' in skill '{name}' "
            f"before {action}."
        )
    return None


def _is_locked_or_pinned(skill_md: Path) -> bool:
    try:
        raw = skill_md.read_text(encoding="utf-8")
    except OSError:
        return False
    meta, _ = _parse_frontmatter(raw)
    return (
        meta.get("locked", "").strip().lower() in _TRUTHY_VALUES
        or meta.get("pinned", "").strip().lower() in _TRUTHY_VALUES
    )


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


def _err(message: str) -> str:
    return json.dumps({"ok": False, "error": message}, ensure_ascii=False)


def _check_relative_no_traversal(file_path: str) -> str:
    fp = file_path.strip()
    if not fp:
        raise ValueError("Missing required 'file_path'.")
    if Path(fp).is_absolute() or fp.startswith(("/", "\\")):
        raise ValueError("Invalid file_path: must be a relative path inside the skill directory.")
    if ".." in Path(fp).parts or ".." in fp.replace("\\", "/").split("/"):
        raise ValueError("Invalid file_path: path traversal ('..') is not allowed.")
    return fp


def _ensure_within_skill_dir(skill_dir: Path, target: Path, fp: str) -> None:
    skill_dir_resolved = skill_dir.resolve()
    target_resolved = target.resolve()
    if target_resolved == skill_dir_resolved or not target_resolved.is_relative_to(skill_dir_resolved):
        raise ValueError(f"Path '{fp}' escapes skill directory boundary.")


def _resolve_read_path(skill_dir: Path, file_path: str) -> Path:
    fp = _check_relative_no_traversal(file_path)
    target = skill_dir / fp
    _ensure_within_skill_dir(skill_dir, target, fp)
    return target


def _resolve_supporting_path(skill_dir: Path, file_path: str, *, allow_skill_md: bool = False) -> Path:
    fp = _check_relative_no_traversal(file_path)
    parts = Path(fp).parts
    if allow_skill_md and fp == "SKILL.md":
        target = skill_dir / "SKILL.md"
    else:
        if not parts or parts[0] not in ALLOWED_SUBDIRS:
            allowed = ", ".join(sorted(ALLOWED_SUBDIRS))
            raise ValueError(f"file_path must be under one of: {allowed}.")
        if len(parts) < 2:
            raise ValueError(f"file_path must name a file under '{parts[0]}/', not just the directory.")
        target = skill_dir / fp

    cur = skill_dir
    for part in target.relative_to(skill_dir).parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"Symlinks are not allowed in skill file_path '{fp}'.")

    _ensure_within_skill_dir(skill_dir, target, fp)
    return target


def _check_background_mutation_guard(skill_md: Path, name: str) -> str | None:
    if is_background_review() and _is_locked_or_pinned(skill_md):
        return f"Skill '{name}' is locked/pinned and cannot be modified during background review."
    return None


def _run_read(root: Path, name: str, category: str, arguments: dict[str, Any]) -> str:
    path = _find_existing(root, name, category)
    if path is None:
        return _err(f"Skill '{name}' not found.")
    skill_dir = path.parent
    raw_fp = arguments.get("file_path")
    file_path = str(raw_fp).strip() if isinstance(raw_fp, str) else ""
    if file_path:
        target = _resolve_read_path(skill_dir, file_path)
        if not target.is_file():
            return _err(f"File '{file_path}' not found in skill '{name}'.")
        _mark_read(target)
        return json.dumps(
            {
                "ok": True,
                "name": name,
                "file_path": file_path,
                "content": target.read_text(encoding="utf-8"),
            },
            ensure_ascii=False,
        )

    _ensure_within_skill_dir(skill_dir, path, "SKILL.md")
    _mark_read(path)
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


def _run_patch(root: Path, name: str, category: str, arguments: dict[str, Any]) -> str:
    old_string = arguments.get("old_string")
    new_string = arguments.get("new_string")
    replace_all = bool(arguments.get("replace_all", False))
    if not isinstance(old_string, str) or not old_string:
        return _err("Missing required 'old_string'.")
    if not isinstance(new_string, str):
        return _err("Missing required 'new_string'.")
    if old_string == new_string:
        return _err("old_string and new_string must be different.")
    threat = scan_memory_threat(new_string)
    if threat is not None:
        return _err(f"Rejected unsafe skill content ({threat}).")

    skill_md = _find_existing(root, name, category)
    if skill_md is None:
        return _err(f"Skill '{name}' not found.")
    if guard := _check_background_mutation_guard(skill_md, name):
        return _err(guard)

    skill_dir = skill_md.parent
    raw_fp = arguments.get("file_path")
    file_path = str(raw_fp).strip() if isinstance(raw_fp, str) else ""
    if file_path:
        target_label = file_path
        target = _resolve_supporting_path(skill_dir, file_path, allow_skill_md=True)
    else:
        target_label = "SKILL.md"
        target = skill_md

    if not target.is_file():
        return _err(f"File '{target_label}' not found in skill '{name}'.")
    if rbw := _check_read_before_write(name, target, "patch", target_label):
        return _err(rbw)

    raw = target.read_text(encoding="utf-8")
    count = raw.count(old_string)
    if count == 0:
        return _err(f"old_string not found in '{target_label}'.")
    if count > 1 and not replace_all:
        return _err(
            f"old_string matched {count} times in '{target_label}'; "
            "provide more context or set replace_all=True."
        )

    new_content = raw.replace(old_string, new_string) if replace_all else raw.replace(old_string, new_string, 1)
    if len(new_content.encode("utf-8")) > MAX_SKILL_FILE_BYTES:
        return _err(f"Patched content exceeds {MAX_SKILL_FILE_BYTES} bytes.")
    if target == skill_md and raw.lstrip("\ufeff").startswith("---\n"):
        meta, body = _parse_frontmatter(new_content)
        if not meta.get("name") or not body:
            return _err("Patch would break SKILL.md frontmatter or leave empty body.")

    _atomic_write(target, new_content)
    return json.dumps(
        {
            "ok": True,
            "status": "patched",
            "name": name.strip().lower(),
            "file_path": target_label,
            "replacements": count,
        },
        ensure_ascii=False,
    )


def _run_write_file(root: Path, name: str, category: str, arguments: dict[str, Any]) -> str:
    file_path = str(arguments.get("file_path") or "").strip()
    raw_fc = arguments.get("file_content") if "file_content" in arguments else arguments.get("content")
    if not isinstance(raw_fc, str):
        return _err("Missing required 'content' (or 'file_content').")
    threat = scan_memory_threat(raw_fc)
    if threat is not None:
        return _err(f"Rejected unsafe skill content ({threat}).")
    size = len(raw_fc.encode("utf-8"))
    if size > MAX_SKILL_FILE_BYTES:
        return _err(f"File content is {size} bytes (max {MAX_SKILL_FILE_BYTES} bytes).")

    skill_md = _find_existing(root, name, category)
    if skill_md is None:
        return _err(f"Skill '{name}' not found.")
    if guard := _check_background_mutation_guard(skill_md, name):
        return _err(guard)

    target = _resolve_supporting_path(skill_md.parent, file_path, allow_skill_md=False)
    if target.exists():
        if rbw := _check_read_before_write(name, target, "write_file", file_path):
            return _err(rbw)

    _atomic_write(target, raw_fc)
    return json.dumps(
        {
            "ok": True,
            "status": "written",
            "name": name.strip().lower(),
            "file_path": file_path,
        },
        ensure_ascii=False,
    )


def _run_remove_file(root: Path, name: str, category: str, arguments: dict[str, Any]) -> str:
    file_path = str(arguments.get("file_path") or "").strip()
    skill_md = _find_existing(root, name, category)
    if skill_md is None:
        return _err(f"Skill '{name}' not found.")
    if guard := _check_background_mutation_guard(skill_md, name):
        return _err(guard)

    skill_dir = skill_md.parent
    target = _resolve_supporting_path(skill_dir, file_path, allow_skill_md=False)
    if not target.is_file():
        return _err(f"File '{file_path}' not found in skill '{name}'.")
    if rbw := _check_read_before_write(name, target, "remove_file", file_path):
        return _err(rbw)

    target.unlink()
    parent = target.parent
    while parent != skill_dir and parent.exists():
        try:
            if any(parent.iterdir()):
                break
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent

    return json.dumps(
        {
            "ok": True,
            "status": "removed",
            "name": name.strip().lower(),
            "file_path": file_path,
        },
        ensure_ascii=False,
    )


async def run(root: Path, arguments: dict[str, Any]) -> str:
    """Execute ``skills`` tool action over ``root``."""
    action = str(arguments.get("action") or "list").strip().lower()
    if action not in _VALID_ACTIONS:
        return _err(
            f"Invalid action '{action}'. Use list, read, create, patch, update, "
            "remove, write_file, or remove_file."
        )

    if action == "list":
        return json.dumps({"ok": True, "skills": list_skills(root)}, ensure_ascii=False)

    name = str(arguments.get("name") or "").strip()
    category = str(arguments.get("category") or "").strip()
    if not name:
        return _err("Missing required 'name'.")

    try:
        if action == "read":
            return _run_read(root, name, category, arguments)

        if action == "patch":
            return _run_patch(root, name, category, arguments)

        if action == "write_file":
            return _run_write_file(root, name, category, arguments)

        if action == "remove_file":
            return _run_remove_file(root, name, category, arguments)

        if action == "remove":
            path = _find_existing(root, name, category)
            if path is None:
                return _err(f"Skill '{name}' not found.")
            if guard := _check_background_mutation_guard(path, name):
                return _err(guard)
            if is_background_review():
                return _err("Deleting skills is disabled during background review.")
            shutil.rmtree(path.parent)
            return json.dumps({"ok": True, "status": "removed", "name": name}, ensure_ascii=False)

        description = str(arguments.get("description") or "").strip()
        content = str(arguments.get("content") or "").strip()
        if not content:
            return _err("Missing required 'content'.")
        for field_val in (description, content):
            threat = scan_memory_threat(field_val)
            if threat is not None:
                return _err(f"Rejected unsafe skill content ({threat}).")

        target = _skill_path(root, name, category)
        if action == "create" and target.is_file():
            return _err(f"Skill '{name}' already exists; use action='update'.")
        if action == "update":
            existing = _find_existing(root, name, category)
            if existing is None:
                return _err(f"Skill '{name}' does not exist; use action='create'.")
            if guard := _check_background_mutation_guard(existing, name):
                return _err(guard)
            if rbw := _check_read_before_write(name, existing, "update", "SKILL.md"):
                return _err(rbw)
            target = existing
            if not description:
                old_meta, _ = _parse_frontmatter(existing.read_text(encoding="utf-8"))
                description = old_meta.get("description", "")

        _atomic_write(target, _format_skill(name.strip().lower(), description, content))
        return json.dumps({"ok": True, "status": action + "d", "name": name.strip().lower()}, ensure_ascii=False)
    except ValueError as exc:
        return _err(str(exc))


async def _run_tool(arguments: dict[str, Any], ctx: ToolContext) -> str:
    assert ctx.skills_dir is not None
    return await run(ctx.skills_dir, arguments)


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="skills",
        description=(
            "Manage local procedural Markdown skills stored on disk (separate "
            "from hardware bodies). List, read full instructions or supporting "
            "files, create, patch, update, remove, or manage supporting files "
            "(references/, templates/, scripts/, assets/)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "list",
                        "read",
                        "create",
                        "patch",
                        "update",
                        "remove",
                        "write_file",
                        "remove_file",
                    ],
                    "description": "Skill operation.",
                },
                "name": {"type": "string", "description": "Skill slug name."},
                "category": {"type": "string", "description": "Optional category folder."},
                "description": {"type": "string", "description": "Short one-line description."},
                "content": {
                    "type": "string",
                    "description": "Markdown instructions body (create/update) or supporting file text (write_file).",
                },
                "file_path": {
                    "type": "string",
                    "description": (
                        "Relative path within the skill directory (for read, patch, write_file, "
                        "remove_file). Supporting writes/removals are restricted to references/, "
                        "templates/, scripts/, or assets/."
                    ),
                },
                "old_string": {
                    "type": "string",
                    "description": "Exact text to replace (for patch).",
                },
                "new_string": {
                    "type": "string",
                    "description": "Replacement text; empty string deletes the match (for patch).",
                },
                "replace_all": {
                    "type": "boolean",
                    "description": "Replace all occurrences in patch (default false).",
                    "default": False,
                },
            },
            "required": ["action"],
        },
        run=_run_tool,
        toolsets=frozenset({"voice"}),
        enabled=lambda ctx: ctx.skills_dir is not None,
    ),
)
