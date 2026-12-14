import asyncio
import logging
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Any, TypeVar
from urllib.parse import urlsplit

import httpx

from roleradar.ai.providers import LLMProvider
from roleradar.ai.providers.common import ProviderFatalError, parse_checked
from roleradar.ai.tools import build_tools
from roleradar.models import Job, Provider, ProviderType, Resume
from roleradar.prep.leetcode import company_problems
from roleradar.prep.prompts import (
    CONCEPTS_SCHEMA,
    CONCEPTS_SYSTEM,
    FOCUS_SCHEMA,
    FOCUS_SYSTEM,
    QUESTION_KINDS,
    QUESTIONS_SCHEMA,
    QUESTIONS_SHAPE,
    QUESTIONS_SYSTEM,
    focus_prompt,
    job_prompt,
    questions_prompt,
)
from roleradar.schemas import AppSettingsOut

log = logging.getLogger(__name__)
T = TypeVar("T")

MAX_AGENT_STEPS = 10
MAX_CONCEPTS = 12
MAX_QUESTIONS = 15
MAX_FOCUS = 6


@dataclass
class Pack:
    leetcode: list[dict[str, Any]] = field(default_factory=list)
    concepts: list[dict[str, Any]] = field(default_factory=list)
    questions: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    failed: bool = False


def search_available(provider_row: Provider, app_settings: AppSettingsOut) -> bool:
    if provider_row.type == ProviderType.local:
        return bool(app_settings.searxng_url)
    return bool(provider_row.web_search)


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def coerce_concepts(raw: Any) -> list[dict[str, str]]:
    items = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and (concept := _text(item.get("concept"))):
            priority = "core" if _text(item.get("priority")).lower() == "core" else "useful"
            items.append({"concept": concept, "why": _text(item.get("why")), "priority": priority})
    return sorted(items[:MAX_CONCEPTS], key=lambda c: c["priority"] != "core")


def filter_questions(raw: Any, citations: list[str]) -> list[dict[str, Any]]:
    """Keep only questions with an http(s) source; flag sources the provider did not cite."""
    cited_hosts = {_host(url) for url in citations if url}
    kept, seen = [], set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        question, url = _text(item.get("question")), _text(item.get("source_url"))
        if not question or urlsplit(url).scheme not in ("http", "https") or not _host(url):
            continue
        if question.lower() in seen:
            continue
        seen.add(question.lower())
        kind = _text(item.get("kind")).lower()
        kept.append(
            {
                "question": question,
                "kind": kind if kind in QUESTION_KINDS else "domain",
                "source_url": url,
                "source_title": _text(item.get("source_title")) or _host(url),
                "unverified": bool(cited_hosts) and _host(url) not in cited_hosts,
            }
        )
    return kept[:MAX_QUESTIONS]


def coerce_focus(raw: Any) -> list[dict[str, str]]:
    items = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and (concept := _text(item.get("concept"))):
            items.append(
                {"concept": concept, "why": _text(item.get("why")), "action": _text(item.get("action"))}
            )
    return items[:MAX_FOCUS]


async def _concepts(provider: LLMProvider, job: Job) -> list[dict[str, str]]:
    data = await provider.complete_json(CONCEPTS_SYSTEM, job_prompt(job), CONCEPTS_SCHEMA)
    return coerce_concepts(data.get("concepts"))


async def _questions(
    provider: LLMProvider, job: Job, app_settings: AppSettingsOut, client: httpx.AsyncClient
) -> list[dict[str, Any]]:
    tools = build_tools(client, app_settings)
    agent = await provider.run_agent(QUESTIONS_SYSTEM, questions_prompt(job), tools, MAX_AGENT_STEPS)
    try:
        data = parse_checked(agent.text, QUESTIONS_SHAPE)
    except ValueError:
        data = await provider.complete_json(
            "Convert these interview-research notes into the required JSON. "
            "Drop any question that has no source URL.",
            agent.text,
            QUESTIONS_SCHEMA,
            web_search=True,
        )
    return filter_questions(data.get("questions"), agent.citations)


async def build_pack(
    job: Job,
    provider: LLMProvider | None,
    provider_row: Provider | None,
    app_settings: AppSettingsOut,
    client: httpx.AsyncClient,
) -> Pack:
    pack = Pack()
    failures: list[bool] = []
    fatal_reported = False

    async def section(name: str, work: Awaitable[T]) -> T | None:
        nonlocal fatal_reported
        try:
            result = await work
            failures.append(False)
            return result
        except Exception as e:  # noqa: BLE001 - one source failing must not sink the others
            log.warning("interview prep %s failed for job %s: %s", name, job.id, e)
            failures.append(True)
            if isinstance(e, ProviderFatalError):
                if not fatal_reported:
                    pack.notes.append(f"AI provider error: {e}")
                fatal_reported = True
            else:
                pack.notes.append(f"{name} failed: {e}")
            return None

    work = {"leetcode": section("LeetCode lists", company_problems(client, job.company_name))}
    if provider is None or provider_row is None:
        pack.notes.append("No active AI provider: the concept checklist and reported questions were skipped.")
    else:
        work["concepts"] = section("Concept checklist", _concepts(provider, job))
        if search_available(provider_row, app_settings):
            work["questions"] = section("Reported questions", _questions(provider, job, app_settings, client))
        else:
            pack.notes.append(
                "Reported questions need web search: turn on 'Web search' for this provider in AI Settings "
                "(local providers need a SearXNG URL instead)."
            )
    results = dict(zip(work, await asyncio.gather(*work.values()), strict=True))

    pack.leetcode = results.get("leetcode") or []
    pack.concepts = results.get("concepts") or []
    pack.questions = results.get("questions") or []
    if results.get("leetcode") == []:
        pack.notes.append(f"No company-tagged LeetCode list found for {job.company_name}.")
    if results.get("questions") == []:
        pack.notes.append(f"No reported interview questions with a source were found for {job.company_name}.")
    pack.failed = all(failures)
    return pack


async def build_focus(
    provider: LLMProvider, resume: Resume, job: Job, watchouts: list[str], concepts: list[dict[str, Any]]
) -> list[dict[str, str]]:
    data = await provider.complete_json(
        FOCUS_SYSTEM, focus_prompt(resume, job, watchouts, concepts), FOCUS_SCHEMA
    )
    return coerce_focus(data.get("focus"))
