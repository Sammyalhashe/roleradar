import json
import os
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from html import unescape
from typing import Any
from urllib.parse import urljoin

import httpx
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from roleradar.ai import tools
from roleradar.config import get_settings
from roleradar.scrapers.base import CompanyRef, ProbeResult, RawPosting
from roleradar.scrapers.jsonld import extract_job_postings

URL_KEYS = ("absolute_url", "hostedUrl", "jobUrl", "applyUrl", "url", "link")
TITLE_KEYS = ("title", "text", "name", "position")
JOB_PATH_HINTS = ("/job", "/career", "/position", "/opening", "/role")
MAX_CAREERS_PAGE_BYTES = 10 * 1024 * 1024
NON_JOB_LINK_TEXT = {"careers", "jobs", "open roles", "open positions", "apply", "view all jobs", "home"}


async def guard_request(route, allowed: set[tuple[str, int]]) -> None:
    """Every browser request, redirect hops included, must pass the same SSRF guard as plain fetches."""
    url = route.request.url
    for _ in range(tools.MAX_REDIRECTS + 1):
        try:
            await tools.ensure_public_url(url, allowed)
        except tools.BlockedURLError:
            break
        # The browser follows a fulfilled redirect without routing it again, so hops are followed here.
        response = await route.fetch(url=url, max_redirects=0)
        location = response.headers.get("location")
        if not (300 <= response.status < 400 and location):
            await route.fulfill(response=response)
            return
        url = urljoin(url, location)
    await route.abort("blockedbyclient")


async def render_page(url: str) -> str:
    from playwright.async_api import async_playwright  # noqa: PLC0415  (heavy, optional)

    allowed = get_settings().fetch_allowed_host_ports
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page(service_workers="block")
            await page.route("**/*", lambda route: guard_request(route, allowed))
            await page.goto(url, wait_until="networkidle", timeout=20_000)
            return await page.content()
        finally:
            await browser.close()


def _first(item: dict, keys: tuple[str, ...]) -> str | None:
    return next((item[k] for k in keys if isinstance(item.get(k), str) and item[k]), None)


def _job_lists(node: Any):
    if isinstance(node, list):
        if node and all(isinstance(i, dict) and _first(i, TITLE_KEYS) and _first(i, URL_KEYS) for i in node):
            yield node
        else:
            for item in node:
                yield from _job_lists(item)
    elif isinstance(node, dict):
        for value in node.values():
            yield from _job_lists(value)


def _from_json(data: Any, company: CompanyRef, page_url: str) -> list[RawPosting]:
    postings = []
    for jobs in _job_lists(data):
        for job in jobs:
            location = job.get("location")
            location = location.get("name", "") if isinstance(location, dict) else location or ""
            description = job.get("description") or job.get("content") or ""
            postings.append(
                RawPosting(
                    source="custom",
                    company_name=company.name,
                    title=_first(job, TITLE_KEYS) or "",
                    url=urljoin(page_url, _first(job, URL_KEYS) or ""),
                    external_id=str(job["id"]) if job.get("id") else None,
                    location=location if isinstance(location, str) else "",
                    description=unescape(description) if isinstance(description, str) else "",
                    description_is_html=True,
                )
            )
    return postings


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _from_feed(text: str, company: CompanyRef) -> list[RawPosting]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []
    postings = []
    for entry in root.iter():
        if _local(entry.tag) not in ("item", "entry"):
            continue
        fields = {_local(child.tag): child for child in entry}
        title = fields.get("title")
        link = fields.get("link")
        url = (link.get("href") or link.text) if link is not None else None
        if title is None or not title.text or not url:
            continue
        body = next((fields[k] for k in ("description", "summary", "content") if k in fields), None)
        postings.append(
            RawPosting(
                source="custom",
                company_name=company.name,
                title=title.text.strip(),
                url=url.strip(),
                external_id=getattr(fields.get("guid"), "text", None),
                description=unescape(body.text or "") if body is not None else "",
                description_is_html=True,
            )
        )
    return postings


def _from_links(html: str, company: CompanyRef, page_url: str) -> list[RawPosting]:
    seen: set[str] = set()
    postings = []
    for anchor in HTMLParser(html).css("a[href]"):
        href = urljoin(page_url, anchor.attributes["href"] or "")
        text = " ".join(anchor.text().split())
        is_job_path = any(h in href.lower() for h in JOB_PATH_HINTS)
        if not is_job_path or href.rstrip("/") == page_url.rstrip("/") or href in seen:
            continue
        if not 5 <= len(text) <= 120 or text.lower() in NON_JOB_LINK_TEXT:
            continue
        seen.add(href)
        postings.append(RawPosting(source="custom", company_name=company.name, title=text, url=href))
    return postings


def _from_html(html: str, company: CompanyRef, page_url: str, *, with_links: bool) -> list[RawPosting]:
    postings = extract_job_postings(html, "custom", page_url, company.name)
    if not postings and with_links:
        postings = _from_links(html, company, page_url)
    return postings


class GenericConnector:
    ats_type = "custom"

    def __init__(
        self,
        *,
        use_playwright: bool | None = None,
        renderer: Callable[[str], Awaitable[str]] | None = None,
    ):
        if use_playwright is None:
            use_playwright = os.environ.get("ROLERADAR_DISABLE_PLAYWRIGHT") != "1"
        self.use_playwright = use_playwright
        self.renderer = renderer or render_page

    async def fetch(self, client: httpx.AsyncClient, company: CompanyRef) -> list[RawPosting]:
        url = company.careers_url
        if not url:
            return []
        fetched = await tools.fetch_bytes(
            client,
            url,
            get_settings().fetch_allowed_host_ports,
            max_bytes=MAX_CAREERS_PAGE_BYTES,
            truncate=False,
        )
        url, text = fetched.url, fetched.text
        stripped = text.lstrip()
        if "json" in fetched.content_type or stripped[:1] in "{[":
            return _from_json(json.loads(text), company, url)
        if stripped.startswith("<?xml") or "<rss" in stripped[:500] or "<feed" in stripped[:500]:
            return _from_feed(text, company)
        postings = _from_html(text, company, url, with_links=False)
        if postings or not self.use_playwright:
            return postings
        return _from_html(await self.renderer(url), company, url, with_links=True)

    async def probe(self, client: httpx.AsyncClient, slug: str) -> ProbeResult:
        postings = await self.fetch(client, CompanyRef(None, slug, "custom", slug, slug))
        return ProbeResult(bool(postings), len(postings), f"{len(postings)} jobs")
