import logging
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from roleradar.ai.providers import LLMProvider
from roleradar.ai.providers.common import parse_checked
from roleradar.ai.tools import build_tools
from roleradar.contacts.prompts import (
    CONFIDENCES,
    CONTACT_ROLES,
    CONTACTS_SCHEMA,
    CONTACTS_SHAPE,
    CONTACTS_SYSTEM,
    contacts_prompt,
)
from roleradar.models import Job, Provider
from roleradar.prep.generate import MAX_AGENT_STEPS, _host, _text, search_available
from roleradar.ranking.prompt import _plain_description
from roleradar.schemas import AppSettingsOut

log = logging.getLogger(__name__)

MAX_AI_CONTACTS = 3
MAX_EMAIL_PATTERN_CHARS = 100
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
NAMED_CONTACT = re.compile(
    r"(?i:reach out to|contact|email|speak (?:with|to))\s+([A-Z][a-z]+(?:\s+[A-Z][a-z'-]+){1,2})\b"
)
NOISE_MAILBOXES = ("noreply", "no-reply", "donotreply", "privacy", "accommodation", "accessibility", "legal")
GENERIC_RECRUITING_MAILBOXES = (
    "careers",
    "recruiting",
    "recruiter",
    "recruitment",
    "jobs",
    "talent",
    "hiring",
)
NON_NAME_WORDS = {"us", "human", "resources", "team", "recruiting", "talent", "support", "hr", "the"}


@dataclass
class ContactsResult:
    contacts: list[dict[str, Any]] = field(default_factory=list)
    email_pattern: str | None = None
    notes: list[str] = field(default_factory=list)
    failed: bool = False
    error: str | None = None


def _contact(name: str, title: str, role: str, source: str, source_url: str, **extra: Any) -> dict[str, Any]:
    return {
        "name": name,
        "title": title,
        "role": role,
        "email": None,
        "profile_url": None,
        "source_url": source_url,
        "confidence": "medium",
        "why": "",
        "unverified": False,
        "source": source,
    } | extra


def parse_posting(job: Job) -> list[dict[str, Any]]:
    """Contacts named in the posting text itself; no AI involved."""
    text = _plain_description(job.description or "")
    found: list[dict[str, Any]] = []
    seen_emails: set[str] = set()
    for match in EMAIL.finditer(text):
        email = match.group(0).lower()
        mailbox = email.split("@")[0]
        if email in seen_emails or any(mailbox.startswith(noise) for noise in NOISE_MAILBOXES):
            continue
        seen_emails.add(email)
        generic = mailbox in GENERIC_RECRUITING_MAILBOXES
        found.append(
            _contact(
                email,
                "Recruiting inbox" if generic else "",
                "recruiter" if generic else "team_member",
                "posting",
                job.canonical_url,
                email=email,
                why="Listed in the job posting",
            )
        )
    seen_names: set[str] = set()
    for match in NAMED_CONTACT.finditer(text):
        name = match.group(1)
        words = {word.lower() for word in name.split()}
        if words & NON_NAME_WORDS or name.lower() in seen_names:
            continue
        seen_names.add(name.lower())
        found.append(
            _contact(name, "", "recruiter", "posting", job.canonical_url, why="Named in the job posting")
        )
    return found


def _http_url(value: Any) -> str | None:
    url = _text(value)
    return url if urlsplit(url).scheme in ("http", "https") and _host(url) else None


def filter_contacts(raw: Any, citations: list[str]) -> list[dict[str, Any]]:
    """Keep only people with an http(s) source; flag sources the provider did not cite."""
    cited_hosts = {_host(url) for url in citations if url}
    kept, seen = [], set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name, source_url = _text(item.get("name")), _http_url(item.get("source_url"))
        if not name or source_url is None or name.lower() in seen:
            continue
        seen.add(name.lower())
        role, confidence = _text(item.get("role")).lower(), _text(item.get("confidence")).lower()
        kept.append(
            _contact(
                name,
                _text(item.get("title")),
                role if role in CONTACT_ROLES else "team_member",
                "ai",
                source_url,
                profile_url=_http_url(item.get("profile_url")),
                confidence=confidence if confidence in CONFIDENCES else "low",
                why=_text(item.get("why")),
                unverified=bool(cited_hosts) and _host(source_url) not in cited_hosts,
            )
        )
    return kept[:MAX_AI_CONTACTS]


def _email_pattern(raw: Any) -> str | None:
    pattern = _text(raw)
    return pattern if "@" in pattern and len(pattern) <= MAX_EMAIL_PATTERN_CHARS else None


async def _search_people(
    provider: LLMProvider, job: Job, app_settings: AppSettingsOut, client: httpx.AsyncClient
) -> tuple[list[dict[str, Any]], str | None]:
    tools = build_tools(client, app_settings)
    agent = await provider.run_agent(CONTACTS_SYSTEM, contacts_prompt(job), tools, MAX_AGENT_STEPS)
    try:
        data = parse_checked(agent.text, CONTACTS_SHAPE)
    except ValueError:
        data = await provider.complete_json(
            "Convert these research notes into the required JSON. Drop any person without a source URL.",
            agent.text,
            CONTACTS_SCHEMA,
            web_search=True,
        )
    return filter_contacts(data.get("contacts"), agent.citations), _email_pattern(data.get("email_pattern"))


def _merge(posting: list[dict[str, Any]], found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged, names = list(posting), {c["name"].lower() for c in posting}
    for contact in found:
        if contact["name"].lower() not in names:
            merged.append(contact)
    return merged


async def build_contacts(
    job: Job,
    provider: LLMProvider | None,
    provider_row: Provider | None,
    app_settings: AppSettingsOut,
    client: httpx.AsyncClient,
) -> ContactsResult:
    result = ContactsResult(contacts=parse_posting(job))
    if provider is None or provider_row is None:
        result.notes.append("No active AI provider: only contacts listed in the posting are shown.")
    elif not search_available(provider_row, app_settings):
        result.notes.append(
            "Set a SearXNG URL in settings to search for people "
            "(hosted providers need 'Web search' turned on instead)."
        )
    else:
        try:
            found, result.email_pattern = await _search_people(provider, job, app_settings, client)
            result.contacts = _merge(result.contacts, found)
            if not found:
                result.notes.append(f"No sourced people were found for {job.company_name}.")
        except Exception as e:  # noqa: BLE001 - the posting contacts are still worth showing
            log.warning("contact search failed for job %s: %s", job.id, e)
            result.notes.append(f"Search failed: {e}")
            result.failed = not result.contacts
            result.error = str(e) or type(e).__name__
    return result
