from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from roleradar.ai.providers.base import LLMProvider
from roleradar.ai.providers.common import parse_checked
from roleradar.ai.tools import build_tools
from roleradar.models import AtsType, Company, Resume, VerifyStatus
from roleradar.schemas import AppSettingsOut
from roleradar.scrapers.base import RawPosting

DISCOVERY_SOURCE = "ai_discovery"
SLUG_ATS_TYPES = {AtsType.greenhouse, AtsType.ashby, AtsType.lever}
MAX_KNOWN_COMPANIES = 150
MAX_STEPS = 10

_STR = {"type": "string"}
DISCOVERY_SCHEMA = {
    "type": "object",
    "properties": {
        "roles": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"company": _STR, "title": _STR, "url": _STR, "location": _STR, "why": _STR},
                "required": ["company", "title", "url"],
            },
        },
        "boards": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": _STR,
                    "category": _STR,
                    "ats_type": _STR,
                    "slug": {"type": ["string", "null"]},
                    "careers_url": {"type": ["string", "null"]},
                },
                "required": ["name", "ats_type"],
            },
        },
    },
    "required": ["roles", "boards"],
}

TOP_LEVEL_SHAPE = {
    "type": "object",
    "properties": {"roles": {"type": "array"}},
    "required": ["roles"],
}

SYSTEM_PROMPT = """\
You are a job-discovery agent for one specific candidate resume. Find currently open roles that \
fit it well and job boards worth watching. Use the tools: verify guessed ATS board slugs with \
probe_ats_board (greenhouse/ashby/lever), read careers pages with fetch_page, scan Hacker News \
'Who is hiring' with query_hn_jobs, and use web search when available.
Only report roles with a real, direct posting URL you actually saw; never invent URLs.
Finish with ONLY this JSON object (no prose, no code fences):
{"roles":[{"company":"","title":"","url":"","location":"","why":""}],
 "boards":[{"name":"","category":"","ats_type":"greenhouse|ashby|lever|custom","slug":"","careers_url":""}]}
"""


@dataclass
class DiscoveryResult:
    postings: list[RawPosting] = field(default_factory=list)
    board_suggestions: list[dict[str, Any]] = field(default_factory=list)


def build_discovery_prompt(resume: Resume, companies: Sequence[Company]) -> str:
    needs = [c for c in companies if c.verify_status == VerifyStatus.needs_discovery]
    known = [c.name for c in companies if c.verify_status != VerifyStatus.needs_discovery][
        :MAX_KNOWN_COMPANIES
    ]
    tags = ", ".join(resume.track_tags or []) or "none"
    needs_lines = "\n".join(
        f"- {c.name} (category: {c.category}, last tried: {c.ats_type}/{c.slug})" for c in needs
    )
    return f"""\
Resume label: "{resume.label}"
Track tags: {tags}
Target domain: {resume.label} ({tags})
Standing context: {resume.standing_context or "none"}

Resume text:
{resume.extracted_text[:8000]}

Companies whose job board could not be verified; find their correct board (ATS + slug or careers URL):
{needs_lines or "- none"}

Already watched (do not suggest these boards again, but roles there are fine):
{", ".join(known) or "none"}

Find up to 15 strong-fit open roles for this resume, and suggest boards for the unverified companies \
plus any new high-signal companies in the target domain."""


async def discover(
    provider: LLMProvider,
    resume: Resume,
    companies: Sequence[Company],
    app_settings: AppSettingsOut,
    client: httpx.AsyncClient,
) -> DiscoveryResult:
    tools = build_tools(client, app_settings)
    agent = await provider.run_agent(
        SYSTEM_PROMPT, build_discovery_prompt(resume, companies), tools, MAX_STEPS
    )
    try:
        data = parse_checked(agent.text, TOP_LEVEL_SHAPE)
    except ValueError:
        data = await provider.complete_json(
            "Convert these job-discovery notes into the required JSON. Drop anything without a URL.",
            agent.text,
            DISCOVERY_SCHEMA,
            web_search=True,
        )
    return DiscoveryResult(
        postings=_postings(data.get("roles"), resume),
        board_suggestions=_boards(data.get("boards"), companies),
    )


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _is_http_url(value: str) -> bool:
    return value.startswith(("http://", "https://")) and len(value) > 10


def _postings(roles: Any, resume: Resume) -> list[RawPosting]:
    postings, seen = [], set()
    for role in roles if isinstance(roles, list) else []:
        if not isinstance(role, dict):
            continue
        company, title, url = _text(role.get("company")), _text(role.get("title")), _text(role.get("url"))
        if not (company and title and _is_http_url(url)) or url in seen:
            continue
        seen.add(url)
        why = _text(role.get("why"))
        postings.append(
            RawPosting(
                source=DISCOVERY_SOURCE,
                company_name=company,
                title=title,
                url=url,
                location=_text(role.get("location")),
                description=why,
                extra={"why": why, "discovered_for_resume_id": resume.id},
            )
        )
    return postings


def _boards(boards: Any, companies: Sequence[Company]) -> list[dict[str, Any]]:
    existing = {
        (c.ats_type, (c.slug or "").lower())
        for c in companies
        if c.verify_status != VerifyStatus.needs_discovery
    }
    suggestions, seen = [], set()
    for board in boards if isinstance(boards, list) else []:
        if not isinstance(board, dict) or not _text(board.get("name")):
            continue
        ats_type = _text(board.get("ats_type")).lower()
        ats_type = ats_type if ats_type in AtsType.__members__ else AtsType.custom.value
        slug = _text(board.get("slug")) or None
        careers_url = _text(board.get("careers_url")) or None
        careers_url = careers_url if careers_url and _is_http_url(careers_url) else None
        if (ats_type in SLUG_ATS_TYPES and not slug) or (ats_type not in SLUG_ATS_TYPES and not careers_url):
            continue
        key = (ats_type, (slug or careers_url or "").lower())
        if key in existing or key in seen:
            continue
        seen.add(key)
        suggestions.append(
            {
                "name": _text(board.get("name")),
                "category": _text(board.get("category")) or "AI Discovery",
                "ats_type": ats_type,
                "slug": slug,
                "careers_url": careers_url,
            }
        )
    return suggestions
