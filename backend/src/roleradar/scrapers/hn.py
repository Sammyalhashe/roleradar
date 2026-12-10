import html
import re
from datetime import UTC, datetime

import httpx

from roleradar.config import get_settings
from roleradar.scrapers.base import CompanyRef, ProbeResult, RawPosting
from roleradar.scrapers.util import parse_iso

ROLE_CUE = re.compile(r"engineer|developer|\bsre\b|researcher|architect|scientist|infra|\bswe\b|quant", re.I)
LOCATION_CUE = re.compile(
    r"remote|onsite|on-site|hybrid|\bnyc\b|new york|san francisco|\bsf\b|london|berlin|chicago|boston|"
    r"austin|seattle|,\s?[A-Z]{2}\b|\busa?\b|europe",
    re.I,
)


def comment_text(raw_html: str) -> str:
    text = re.sub(r"<(?:p|br)\s*/?>", "\n", raw_html)
    text = re.sub(r"<a [^>]*href=\"([^\"]+)\"[^>]*>.*?</a>", r"\1", text)
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def parse_header(first_line: str) -> tuple[str, str, str] | None:
    parts = [p.strip() for p in first_line.split("|") if p.strip()]
    if len(parts) < 2:
        return None
    company, rest = parts[0], parts[1:]
    role = next((p for p in rest if ROLE_CUE.search(p)), rest[0])
    location = next((p for p in rest if p != role and LOCATION_CUE.search(p)), "")
    return company, role, location


def matches_keywords(text: str, keywords: list[str]) -> bool:
    if not keywords:
        return True
    lowered = text.lower()
    return any(re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", lowered) for k in keywords)


def _posting_from_comment(comment: dict, keywords: list[str]) -> RawPosting | None:
    if not comment.get("text") or comment.get("deleted") or comment.get("dead"):
        return None
    text = comment_text(comment["text"])
    header = parse_header(text.split("\n", 1)[0])
    if header is None or not matches_keywords(text, keywords):
        return None
    company, role, location = header
    comment_id = str(comment["id"])
    created = comment.get("created_at_i")
    return RawPosting(
        source="hn",
        company_name=company,
        title=role,
        url=f"https://news.ycombinator.com/item?id={comment_id}",
        external_id=comment_id,
        location=location,
        description=text,
        posted_at=datetime.fromtimestamp(created, UTC) if created else parse_iso(comment.get("created_at")),
    )


class HnConnector:
    ats_type = "hn"

    async def _latest_story_id(self, client: httpx.AsyncClient) -> int | None:
        base = get_settings().hn_algolia_base.rstrip("/")
        response = await client.get(f"{base}/api/v1/search_by_date?tags=story,author_whoishiring")
        response.raise_for_status()
        for hit in response.json().get("hits", []):
            if "who is hiring" in (hit.get("title") or "").lower():
                return int(hit["objectID"])
        return None

    async def fetch(self, client: httpx.AsyncClient, company: CompanyRef) -> list[RawPosting]:
        story_id = await self._latest_story_id(client)
        if story_id is None:
            return []
        base = get_settings().hn_algolia_base.rstrip("/")
        response = await client.get(f"{base}/api/v1/items/{story_id}")
        response.raise_for_status()
        keywords = [k.strip().lower() for k in (company.slug or "").split(",") if k.strip()]
        comments = response.json().get("children", [])
        return [p for c in comments if (p := _posting_from_comment(c, keywords))]

    async def probe(self, client: httpx.AsyncClient, slug: str) -> ProbeResult:
        story_id = await self._latest_story_id(client)
        if story_id is None:
            return ProbeResult(False, 0, "no Who is hiring thread found")
        return ProbeResult(True, 0, f"latest thread {story_id}")
