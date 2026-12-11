import asyncio
import ipaddress
import json
import re
import socket
from contextlib import aclosing
from dataclasses import dataclass
from functools import partial
from urllib.parse import urljoin, urlsplit

import httpx

from roleradar.ai.providers.base import Tool
from roleradar.schemas import AppSettingsOut

MAX_PAGE_CHARS = 15_000
MAX_REDIRECTS = 5
MAX_BODY_BYTES = 2_000_000
FETCH_DEADLINE_S = 30
PROBE_ATS_TYPES = ("greenhouse", "ashby", "lever")
USER_AGENT = "Mozilla/5.0 (compatible; RoleRadar/0.1; +self-hosted job radar)"


class BlockedURLError(ValueError):
    pass


def _host_port(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    return (parts.hostname or "").lower(), parts.port or (443 if parts.scheme == "https" else 80)


_NAT64_NETWORKS = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))


def is_public_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if not address.is_global:
        return False
    if isinstance(address, ipaddress.IPv4Address):
        return True
    if any(address in network for network in _NAT64_NETWORKS):
        return False
    embedded = [address.ipv4_mapped, address.sixtofour, *(address.teredo or ())]
    return all(is_public_address(v4) for v4 in embedded if v4 is not None)


async def _resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0].split("%")[0] for info in infos))


async def ensure_public_url(url: str, allowed: set[tuple[str, int]] = frozenset()) -> str | None:
    """SSRF guard: reject non-http(s) or non-public hosts; return the validated IP to pin."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BlockedURLError("only absolute http(s) URLs are allowed")
    host, port = _host_port(url)
    if (host, port) in allowed:
        return None
    try:
        addresses = await _resolve(host, port)
    except OSError as e:
        raise BlockedURLError(f"cannot resolve {host}: {e}") from e
    for text in addresses:
        if not is_public_address(ipaddress.ip_address(text)):
            raise BlockedURLError(f"{host} resolves to non-public address {text}")
    if not addresses:
        raise BlockedURLError(f"cannot resolve {host}")
    return addresses[0]


def html_to_text(html: str) -> str:
    from selectolax.lexbor import LexborHTMLParser

    tree = LexborHTMLParser(html)
    for node in tree.css("script, style, noscript, svg, template, iframe"):
        node.decompose()
    root = tree.body or tree.root
    text = root.text(separator="\n") if root else ""
    lines = (re.sub(r"\s+", " ", line).strip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _snippet(text: str) -> str:
    return re.sub(r"\s+", " ", text)[:300]


def _truncate(text: str, limit: int = MAX_PAGE_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n…[truncated {len(text) - limit} chars]"


async def probe_ats_board(client: httpx.AsyncClient, provider: str, slug: str) -> str:
    from roleradar.scrapers import get_connector

    provider = provider.strip().lower()
    if provider not in PROBE_ATS_TYPES:
        return f"error: provider must be one of {', '.join(PROBE_ATS_TYPES)}"
    result = await get_connector(provider).probe(client, slug.strip())
    return json.dumps(
        {
            "provider": provider,
            "slug": slug,
            "ok": result.ok,
            "job_count": result.job_count,
            "message": result.message,
        }
    )


def _pinned_request(client: httpx.AsyncClient, url: str, pinned_ip: str | None) -> httpx.Request:
    headers = {"User-Agent": USER_AGENT}
    if pinned_ip is None:
        return client.build_request("GET", url, headers=headers)
    original = httpx.URL(url)
    headers["Host"] = original.netloc.decode()
    return client.build_request(
        "GET",
        original.copy_with(host=pinned_ip),
        headers=headers,
        extensions={"sni_hostname": original.host},
    )


class FetchError(RuntimeError):
    pass


class FetchTooLargeError(FetchError):
    pass


@dataclass(frozen=True)
class Fetched:
    url: str
    content_type: str
    encoding: str
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode(self.encoding, errors="replace")

    @property
    def is_html(self) -> bool:
        return "html" in self.content_type or self.text.lstrip()[:15].lower().startswith(
            ("<!doctype", "<html")
        )


async def _read_capped(resp: httpx.Response, max_bytes: int, truncate: bool) -> bytes:
    chunks, size = [], 0
    async for chunk in resp.aiter_bytes():
        chunks.append(chunk)
        size += len(chunk)
        if size > max_bytes:
            if not truncate:
                raise FetchTooLargeError(f"response exceeds {max_bytes} bytes")
            break
    return b"".join(chunks)[:max_bytes]


async def fetch_bytes(
    client: httpx.AsyncClient,
    url: str,
    allowed: set[tuple[str, int]] = frozenset(),
    *,
    max_bytes: int | None = None,
    truncate: bool = True,
) -> Fetched:
    """SSRF-guarded GET following redirects; raises BlockedURLError, FetchError or TimeoutError."""
    max_bytes = MAX_BODY_BYTES if max_bytes is None else max_bytes
    async with asyncio.timeout(FETCH_DEADLINE_S):
        for _ in range(MAX_REDIRECTS + 1):
            pinned_ip = await ensure_public_url(url, allowed)
            request = _pinned_request(client, url, pinned_ip)
            try:
                async with aclosing(await client.send(request, stream=True, follow_redirects=False)) as resp:
                    if resp.is_redirect:
                        url = urljoin(url, resp.headers.get("location", ""))
                        continue
                    if resp.status_code >= 400:
                        raise FetchError(f"HTTP {resp.status_code} fetching {url}")
                    return Fetched(
                        url=url,
                        content_type=resp.headers.get("content-type", "").lower(),
                        encoding=resp.encoding or "utf-8",
                        body=await _read_capped(resp, max_bytes, truncate),
                    )
            except httpx.HTTPError as e:
                raise FetchError(f"{type(e).__name__} fetching {url}: {e}") from e
        raise FetchError("too many redirects")


async def fetch_page(client: httpx.AsyncClient, url: str, allowed: set[tuple[str, int]] = frozenset()) -> str:
    try:
        fetched = await fetch_bytes(client, url, allowed)
    except BlockedURLError as e:
        return f"error: blocked URL ({e})"
    except FetchError as e:
        return f"error: {e}"
    except TimeoutError:
        return f"error: timed out fetching {url}"
    return _truncate(html_to_text(fetched.text) if fetched.is_html else fetched.text)


async def query_hn_jobs(client: httpx.AsyncClient, keywords: str) -> str:
    from roleradar.scrapers import CompanyRef, get_connector

    ref = CompanyRef(id=None, name="Hacker News: Who is hiring?", ats_type="hn", slug=None)
    postings = await get_connector("hn").fetch(client, ref)
    terms = [t for t in re.split(r"[,\s]+", keywords.lower()) if t]

    def hits(p) -> int:
        haystack = f"{p.company_name} {p.title} {p.location} {p.description}".lower()
        return sum(t in haystack for t in terms)

    ranked = sorted((p for p in postings if not terms or hits(p)), key=hits, reverse=True)[:15]
    if not ranked:
        return f"No Hacker News 'Who is hiring' posts matched: {keywords}"
    lines = [
        f"- {p.company_name} | {p.title} | {p.location or 'n/a'} | {p.url}\n  {_snippet(p.description)}"
        for p in ranked
    ]
    return _truncate("\n".join(lines))


async def searxng_search(client: httpx.AsyncClient, base_url: str, query: str) -> str:
    resp = await client.get(f"{base_url.rstrip('/')}/search", params={"q": query, "format": "json"})
    if resp.status_code >= 400:
        return f"error: SearXNG returned HTTP {resp.status_code}"
    results = resp.json().get("results", [])[:8]
    if not results:
        return f"No results for: {query}"
    return _truncate(
        "\n".join(
            f"- {r.get('title', '')} | {r.get('url', '')}\n  {r.get('content', '')[:300]}" for r in results
        )
    )


def build_tools(client: httpx.AsyncClient, app_settings: AppSettingsOut) -> list[Tool]:
    allowed = {_host_port(app_settings.searxng_url)} if app_settings.searxng_url else set()
    tools = [
        Tool(
            name="probe_ats_board",
            description=(
                "Check whether a company has a public job board on an ATS. Returns ok/job_count. "
                "Use to verify a guessed board slug (e.g. provider='greenhouse', slug='stripe')."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "provider": {"type": "string", "enum": list(PROBE_ATS_TYPES)},
                    "slug": {"type": "string", "description": "Board token / company slug"},
                },
                "required": ["provider", "slug"],
            },
            handler=partial(probe_ats_board, client),
        ),
        Tool(
            name="fetch_page",
            description="Fetch a public web page (e.g. a careers page) as text, truncated ~15k chars.",
            parameters={
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Absolute http(s) URL"}},
                "required": ["url"],
            },
            handler=partial(fetch_page, client, allowed=allowed),
        ),
        Tool(
            name="query_hn_jobs",
            description="Search the latest Hacker News 'Who is hiring?' thread for posts matching keywords.",
            parameters={
                "type": "object",
                "properties": {
                    "keywords": {"type": "string", "description": "Space or comma separated keywords"}
                },
                "required": ["keywords"],
            },
            handler=partial(query_hn_jobs, client),
        ),
    ]
    if app_settings.searxng_url:
        tools.append(
            Tool(
                name="searxng_search",
                description="Web search via the self-hosted SearXNG; returns titles, URLs, snippets.",
                parameters={
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
                handler=partial(searxng_search, client, app_settings.searxng_url),
            )
        )
    return tools
