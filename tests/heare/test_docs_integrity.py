"""Documentation integrity, kept by a test rather than by memory.

Active documentation drifts quietly: files move, packages are added, and new
specs land in ``docs/product/`` without an index link. These checks stay fast
and strictly offline, verifying local links, anchor slugs, package coverage in
``docs/architecture.md``, and ``docs/product/`` indexing.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
PACKAGES = ROOT / "packages"

_FENCE_OPEN = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")
_ATX_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$")
# Match inline code spans before links so `` `[example](missing.md)` `` is
# skipped while `` [`code`](real.md) `` still extracts ``real.md``.
_LINK_OR_CODE = re.compile(
    r'(`+)[^\n]*?\1|!?\[(?:`[^`\n]*`|[^\]\n])*\]\(([^)\s]+)(?:\s+"[^"]*")?\)'
)
_INLINE_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_INLINE_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_INLINE_CODE = re.compile(r"`([^`]*)`")
_HTML_TAG = re.compile(r"<[^>]+>")
_NON_SLUG_CHAR = re.compile(r"[^\w\s-]")


def _active_markdown_files() -> list[Path]:
    candidates = [
        ROOT / "AGENTS.md",
        ROOT / "README.md",
        ROOT / "README.uk.md",
        *DOCS.glob("*.md"),
        *(DOCS / "product").glob("*.md"),
        *PACKAGES.glob("**/AGENTS.md"),
        *(ROOT / "firmware").glob("**/AGENTS.md"),
        *DOCS.glob("**/AGENTS.md"),
    ]
    return sorted(
        {
            path
            for path in candidates
            if path.is_file() and "archive" not in path.relative_to(ROOT).parts
        }
    )


def _strip_fenced_code_blocks(text: str) -> str:
    kept: list[str] = []
    fence_char = ""
    fence_len = 0
    for line in text.splitlines(keepends=True):
        if not fence_char:
            match = _FENCE_OPEN.match(line)
            if match:
                seq, rest = match.group(1), match.group(2)
                if seq[0] == "`" and "`" in rest:
                    kept.append(line)
                else:
                    fence_char = seq[0]
                    fence_len = len(seq)
            else:
                kept.append(line)
        else:
            stripped = line.rstrip("\r\n")
            if re.match(
                rf"^[ \t]{{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$",
                stripped,
            ):
                fence_char = ""
                fence_len = 0
    return "".join(kept)


def _extract_local_links(text: str) -> list[str]:
    stripped = _strip_fenced_code_blocks(text)
    targets: list[str] = []
    for match in _LINK_OR_CODE.finditer(stripped):
        target = match.group(2)
        if not target:
            continue
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        targets.append(target)
    return targets


def _github_slug(heading: str) -> str:
    clean = _INLINE_IMAGE.sub(r"\1", heading)
    clean = _INLINE_LINK.sub(r"\1", clean)
    clean = _INLINE_CODE.sub(r"\1", clean)
    clean = _HTML_TAG.sub("", clean).strip().lower()
    clean = _NON_SLUG_CHAR.sub("", clean)
    return clean.replace(" ", "-")


def _heading_slugs(path: Path) -> set[str]:
    stripped = _strip_fenced_code_blocks(path.read_text(encoding="utf-8"))
    slugs: set[str] = set()
    counts: dict[str, int] = {}
    for line in stripped.splitlines():
        match = _ATX_HEADING.match(line)
        if not match:
            continue
        base = _github_slug(match.group(1))
        count = counts.get(base, 0)
        counts[base] = count + 1
        slugs.add(base if count == 0 else f"{base}-{count}")
    return slugs


def test_active_markdown_links_resolve() -> None:
    broken: list[str] = []
    slug_cache: dict[Path, set[str]] = {}

    for source in _active_markdown_files():
        rel_source = source.relative_to(ROOT)
        for raw_target in _extract_local_links(source.read_text(encoding="utf-8")):
            file_part, sep, anchor = raw_target.partition("#")
            target_path = (
                source
                if not file_part
                else (source.parent / unquote(file_part)).resolve()
            )
            if not target_path.is_relative_to(ROOT):
                broken.append(f"{rel_source} -> {raw_target} (escapes repo root)")
                continue
            if not target_path.exists():
                broken.append(f"{rel_source} -> {raw_target} (missing target)")
                continue
            if (
                sep == "#"
                and anchor
                and target_path.suffix == ".md"
                and target_path.is_file()
            ):
                slugs = slug_cache.setdefault(target_path, _heading_slugs(target_path))
                wanted = unquote(anchor).lower()
                if wanted not in slugs:
                    broken.append(
                        f"{rel_source} -> {raw_target} (missing heading #{anchor})"
                    )

    assert not broken, "broken local markdown links:\n" + "\n".join(broken)


def test_all_packages_documented_in_architecture() -> None:
    architecture = (DOCS / "architecture.md").read_text(encoding="utf-8")
    packages = [
        path.name
        for path in sorted(PACKAGES.iterdir())
        if path.is_dir() and path.name.startswith("heare-")
    ]
    missing = [
        pkg
        for pkg in packages
        if not re.search(rf"(?<![\w-]){re.escape(pkg)}(?![\w-])", architecture)
    ]
    assert not missing, f"packages missing from docs/architecture.md: {missing}"


def test_product_docs_are_indexed() -> None:
    index_files = [DOCS / "README.md", DOCS / "product" / "README.md"]
    referenced: set[Path] = set()
    for index in index_files:
        for raw_target in _extract_local_links(index.read_text(encoding="utf-8")):
            file_part = raw_target.partition("#")[0]
            if file_part:
                referenced.add((index.parent / unquote(file_part)).resolve())

    product_docs = [
        path
        for path in sorted((DOCS / "product").glob("*.md"))
        if path.name != "README.md"
    ]
    orphaned = [
        str(path.relative_to(ROOT))
        for path in product_docs
        if path.resolve() not in referenced
    ]
    assert not orphaned, (
        f"product specs not indexed in docs/README.md or docs/product/README.md: {orphaned}"
    )
