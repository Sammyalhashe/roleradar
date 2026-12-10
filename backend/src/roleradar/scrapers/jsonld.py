import html as html_lib
import json
from typing import Any
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from roleradar.scrapers.base import RawPosting
from roleradar.scrapers.util import parse_iso


def _walk(node: Any):
    if isinstance(node, list):
        for item in node:
            yield from _walk(item)
    elif isinstance(node, dict):
        yield node
        for key in ("@graph", "itemListElement", "item"):
            if key in node:
                yield from _walk(node[key])


def _is_job_posting(node: dict) -> bool:
    node_type = node.get("@type")
    return node_type == "JobPosting" or (isinstance(node_type, list) and "JobPosting" in node_type)


def _location(node: dict) -> str:
    places = node.get("jobLocation") or []
    places = places if isinstance(places, list) else [places]
    names = []
    for place in places:
        address = place.get("address", {}) if isinstance(place, dict) else {}
        if isinstance(address, str):
            names.append(address)
            continue
        country = address.get("addressCountry")
        country = country.get("name") if isinstance(country, dict) else country
        parts = [address.get("addressLocality"), address.get("addressRegion"), country]
        names.append(", ".join(p for p in parts if p))
    return "; ".join(n for n in names if n)


def _salary(node: dict) -> tuple[str | None, int | None, int | None]:
    value = (node.get("baseSalary") or {}).get("value") if isinstance(node.get("baseSalary"), dict) else None
    if not isinstance(value, dict):
        return None, None, None
    low, high = value.get("minValue"), value.get("maxValue")
    currency = node["baseSalary"].get("currency", "USD")
    unit = str(value.get("unitText", "")).upper()
    text = f"{currency} {low} - {high} per {unit.lower()}" if low and high else None
    if unit == "YEAR" and low and high:
        return text, int(low), int(high)
    return text, None, None


def extract_job_postings(html: str, source: str, page_url: str, default_company: str) -> list[RawPosting]:
    postings = []
    for script in HTMLParser(html).css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
        except json.JSONDecodeError:
            continue
        for node in filter(_is_job_posting, _walk(data)):
            title = node.get("title") or node.get("name")
            if not title:
                continue
            organization = node.get("hiringOrganization")
            company = organization.get("name") if isinstance(organization, dict) else organization
            identifier = node.get("identifier")
            identifier = identifier.get("value") if isinstance(identifier, dict) else identifier
            salary_text, salary_min, salary_max = _salary(node)
            postings.append(
                RawPosting(
                    source=source,
                    company_name=company or default_company,
                    title=title,
                    url=urljoin(page_url, node.get("url") or node.get("@id") or page_url),
                    external_id=str(identifier) if identifier else None,
                    location=_location(node),
                    description=html_lib.unescape(node.get("description") or ""),
                    description_is_html=True,
                    posted_at=parse_iso(node.get("datePosted")),
                    salary_text=salary_text,
                    salary_min=salary_min,
                    salary_max=salary_max,
                    workplace_type="remote" if node.get("jobLocationType") == "TELECOMMUTE" else None,
                )
            )
    return postings
