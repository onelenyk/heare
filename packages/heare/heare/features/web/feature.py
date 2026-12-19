"""Lightweight native ``web_search`` and ``web_fetch`` tools for ``heare-brain``.

Runs inside the ``lookup`` loop over ``httpx`` (already a dependency).
"""

from __future__ import annotations

import html
import ipaddress
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from heare import keys

NAME = "web"
ABOUT = "Public web search and page fetch."
NEEDS = ()

_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_STYLE_RE = re.compile(r"<(script|style|noscript)\b[^>]*>.*?</\1>", re.I | re.S)
_WS_RE = re.compile(r"[ \t\r\f\v]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")
_DDG_RESULT_RE = re.compile(
    r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
    re.I | re.S,
)
_DDG_SNIPPET_RE = re.compile(
    r'<a[^>]+class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</a>|'
    r'<div[^>]+class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</div>',
    re.I | re.S,
)


def _strip_html(raw: str) -> str:
    no_scripts = _SCRIPT_STYLE_RE.sub(" ", raw)
    with_breaks = re.sub(r"</?(?:p|div|br|li|tr|h[1-6]|section|article)\b[^>]*>", "\n", no_scripts, flags=re.I)
    text = html.unescape(_TAG_RE.sub(" ", with_breaks))
    lines = [_WS_RE.sub(" ", line).strip() for line in text.splitlines()]
    joined = "\n".join(line for line in lines if line)
    return _BLANK_LINES_RE.sub("\n\n", joined).strip()


def _is_public_http_url(url: str) -> tuple[bool, str]:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, "Only http:// and https:// URLs are allowed."
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "Missing hostname in URL."
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        return False, "Localhost/internal hosts are blocked."
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False, "Private or loopback IP addresses are blocked."
    except ValueError:
        pass
    return True, ""


def _unwrap_ddg_url(href: str) -> str:
    parsed = urlparse(href)
    if "duckduckgo.com" in (parsed.netloc or "") and parsed.path.startswith("/l/"):
        qs = parse_qs(parsed.query)
        if "uddg" in qs and qs["uddg"]:
            return unquote(qs["uddg"][0])
    return href


def parse_ddg_html(body: str, limit: int = 5) -> list[dict[str, str]]:
    """Extract search results from DuckDuckGo HTML markup."""
    links = _DDG_RESULT_RE.findall(body)
    snippets = [a or b for a, b in _DDG_SNIPPET_RE.findall(body)]
    results: list[dict[str, str]] = []
    for idx, (href, raw_title) in enumerate(links[:limit]):
        title = _strip_html(raw_title)
        url = _unwrap_ddg_url(html.unescape(href))
        snippet = _strip_html(snippets[idx]) if idx < len(snippets) else ""
        if title and url:
            results.append({"title": title, "url": url, "snippet": snippet})
    return results


async def web_search(arguments: dict[str, Any], *, timeout: float = 10.0) -> str:
    """Search the web via Tavily (if ``TAVILY_API_KEY`` is set) or DuckDuckGo HTML."""
    query = str(arguments.get("query") or "").strip()
    if not query:
        return "Missing 'query' for web_search."
    limit = max(1, min(int(arguments.get("limit") or 5), 10))

    tavily_key = str(keys.get("TAVILY_API_KEY") or "").strip()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            if tavily_key:
                resp = await client.post(
                    "https://api.tavily.com/search",
                    json={"api_key": tavily_key, "query": query, "max_results": limit},
                )
                resp.raise_for_status()
                items = resp.json().get("results") or []
                results = [
                    {
                        "title": str(it.get("title") or "").strip(),
                        "url": str(it.get("url") or "").strip(),
                        "snippet": str(it.get("content") or "").strip()[:280],
                    }
                    for it in items[:limit]
                ]
            else:
                resp = await client.post(
                    "https://html.duckduckgo.com/html/",
                    data={"q": query},
                    headers={"User-Agent": "Mozilla/5.0 (heare web_search)"},
                )
                resp.raise_for_status()
                results = parse_ddg_html(resp.text, limit=limit)
    except Exception as exc:
        return f"Web search failed: {exc}"

    if not results:
        return "No web results found."
    lines = []
    for i, r in enumerate(results, 1):
        line = f"{i}. {r['title']} — {r['url']}"
        if r.get("snippet"):
            line += f"\n   {r['snippet']}"
        lines.append(line)
    return "\n".join(lines)


async def web_fetch(arguments: dict[str, Any], *, timeout: float = 10.0) -> str:
    """Fetch a public HTTP/HTTPS page and return cleaned plain text."""
    url = str(arguments.get("url") or "").strip()
    if not url:
        return "Missing 'url' for web_fetch."
    ok, err = _is_public_http_url(url)
    if not ok:
        return f"Blocked URL: {err}"
    max_chars = max(500, min(int(arguments.get("max_chars") or 6000), 16000))

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            resp = await client.get(
                url,
                headers={"User-Agent": "Mozilla/5.0 (heare web_fetch)"},
            )
            resp.raise_for_status()
            ctype = (resp.headers.get("content-type") or "").lower()
            raw = resp.text
    except Exception as exc:
        return f"Web fetch failed: {exc}"

    text = _strip_html(raw) if "html" in ctype or "<html" in raw[:400].lower() else raw.strip()
    if not text:
        return "Page returned empty text."
    if len(text) > max_chars:
        return text[:max_chars].rstrip() + "…"
    return text


async def setup(k: Any) -> dict[str, Any]:
    async def run_search(call: Any, args: dict[str, Any]) -> str:
        return await web_search(args)

    async def run_fetch(call: Any, args: dict[str, Any]) -> str:
        return await web_fetch(args)

    return {
        "tools": [
            {
                "name": "web_search",
                "model": "web_search",
                "about": (
                    "Search the public web for up-to-date facts, news, or documentation. "
                    "Use this directly for quick lookups instead of delegating to CLI hands."
                ),
                "params": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Search query."},
                        "limit": {
                            "type": "integer",
                            "description": "Maximum results to return (1-10, default 5).",
                        },
                    },
                    "required": ["query"],
                },
                "effect": "local",
                "tier": "read",
                "toolsets": ["voice", "research", "minimal"],
                "run": run_search,
            },
            {
                "name": "web_fetch",
                "model": "web_fetch",
                "about": (
                    "Fetch a public http:// or https:// web page and return its cleaned plain text."
                ),
                "params": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "Public URL to fetch."},
                        "max_chars": {
                            "type": "integer",
                            "description": "Maximum characters to return (default 6000).",
                        },
                    },
                    "required": ["url"],
                },
                "effect": "local",
                "tier": "read",
                "toolsets": ["voice", "research"],
                "run": run_fetch,
            },
        ]
    }
