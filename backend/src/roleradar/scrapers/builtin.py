from urllib.parse import urljoin, urlsplit

import httpx
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from roleradar.config import get_settings
from roleradar.scrapers.base import CompanyRef, ProbeResult, RawPosting
from roleradar.scrapers.jsonld import extract_job_postings


def _cards(html: str, page_url: str) -> list[RawPosting]:
    postings = []
    for card in HTMLParser(html).css('[data-id="job-card"]'):
        title_link = card.css_first('a[data-id="job-card-title"]')
        if title_link is None or not title_link.attributes.get("href"):
            continue
        company = card.css_first('[data-id="company-title"]')
        location = card.css_first('[data-id="job-location"]')
        postings.append(
            RawPosting(
                source="builtin",
                company_name=company.text(strip=True) if company else "Unknown",
                title=title_link.text(strip=True),
                url=urljoin(page_url, title_link.attributes["href"]),
                location=location.text(strip=True) if location else "",
            )
        )
    return postings


class BuiltInConnector:
    ats_type = "builtin"

    async def _search(self, client: httpx.AsyncClient, search_url: str) -> list[RawPosting]:
        parts = urlsplit(search_url)
        url = urljoin(get_settings().builtin_base.rstrip("/") + "/", parts.path.lstrip("/"))
        if parts.query:
            url = f"{url}?{parts.query}"
        response = await client.get(url)
        response.raise_for_status()
        return extract_job_postings(response.text, "builtin", url, "Unknown") or _cards(response.text, url)

    async def fetch(self, client: httpx.AsyncClient, company: CompanyRef) -> list[RawPosting]:
        return await self._search(client, company.careers_url or "")

    async def probe(self, client: httpx.AsyncClient, slug: str) -> ProbeResult:
        postings = await self._search(client, slug)
        return ProbeResult(bool(postings), len(postings), f"{len(postings)} jobs")
