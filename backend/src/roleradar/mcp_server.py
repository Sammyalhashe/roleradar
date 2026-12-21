"""MCP tools over the running app. Mounted inside the FastAPI process because sync state lives in memory.

The shared ROLERADAR_MCP_TOKEN acts as the owner: every tool sees and changes only the owner's data."""

import asyncio
import functools
import hashlib
import hmac
import json
import logging
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from fastapi import FastAPI, HTTPException
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from roleradar import db, ingest, ranking
from roleradar.ai import tools
from roleradar.ai.providers import build_provider
from roleradar.api.companies import _out as company_rows
from roleradar.api.companies import add_company, subscribe, subscriptions_query
from roleradar.api.coverletter import get_letter, start_letter
from roleradar.api.deps import active_provider_row, load_app_settings, provider_config, provider_out
from roleradar.api.jobs import (
    _detail,
    _rows_for_resume,
    _to_row,
    filter_and_sort,
    set_feedback,
    set_override,
    set_status,
)
from roleradar.api.resumes import to_out as resume_out
from roleradar.api.sync import latest_run
from roleradar.auth import owner
from roleradar.config import get_settings
from roleradar.ingest.normalize import normalize
from roleradar.models import (
    OWNER_ID,
    Company,
    Job,
    JobStatusValue,
    Provider,
    Resume,
    SyncRun,
    UserCompany,
    Verdict,
    WorkMode,
)
from roleradar.ownership import job_visible_to
from roleradar.schemas import CompanyCreate, JobFeedback, JobRow, JobSort, SyncRequest
from roleradar.scrapers.base import RawPosting
from roleradar.scrapers.jsonld import extract_job_postings
from roleradar.sync import orchestrator

log = logging.getLogger("roleradar.mcp")
RECENT_PROBLEMS: deque[dict[str, str]] = deque(maxlen=500)

DESCRIPTION_PREVIEW_CHARS = 1500
EXPLANATION_PREVIEW_CHARS = 300
MAX_RESULTS = 100
MAX_LOG_LINES = 200
MAX_AUDITED_VALUE_CHARS = 80
MAX_AUDITED_RESULT_CHARS = 200
COVER_LETTER_WAIT_SECONDS = 60
COVER_LETTER_POLL_SECONDS = 0.25
OPEN_STATUSES = [JobStatusValue.unreviewed, JobStatusValue.saved, JobStatusValue.applied]
VERDICT_NAMES = [v.value for v in Verdict]

mcp = MCPServer(
    "roleradar",
    instructions=(
        "Query and manage a RoleRadar job tracker. Read tools are free. Writes are audited; add_job with "
        "rank_now, start_sync with rank or discover, and generate_cover_letter spend AI credit."
    ),
)


class BufferedStreamHandler(logging.StreamHandler):
    """The app's stderr handler, which also keeps recent WARNING+ records for sync_log."""

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno >= logging.WARNING:
            try:
                RECENT_PROBLEMS.append(
                    {
                        "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="seconds"),
                        "level": record.levelname,
                        "logger": record.name,
                        "message": record.getMessage()[:500],
                    }
                )
            except Exception:  # noqa: BLE001 - a malformed log call must not break logging
                self.handleError(record)
        super().emit(record)


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), default=str, ensure_ascii=False)


def _clip(text: str | None, full: bool, limit: int) -> str:
    text = text or ""
    return text if full or len(text) <= limit else text[:limit].rstrip() + "…"


def _redacted(arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value[:MAX_AUDITED_VALUE_CHARS] + "…"
        if isinstance(value, str) and len(value) > MAX_AUDITED_VALUE_CHARS
        else value
        for key, value in arguments.items()
        if value is not None
    }


def _audited(fn):
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            result = await fn(*args, **kwargs)
        except Exception as e:
            log.info("write tool=%s args=%s result=error: %s", fn.__name__, _redacted(kwargs), e)
            raise
        log.info(
            "write tool=%s args=%s result=%s",
            fn.__name__,
            _redacted(kwargs),
            result[:MAX_AUDITED_RESULT_CHARS],
        )
        return result

    return wrapper


def read_tool(fn):
    return mcp.tool(structured_output=False)(fn)


def write_tool(fn):
    return mcp.tool(structured_output=False)(_audited(fn))


@contextmanager
def _api_errors() -> Iterator[None]:
    try:
        yield
    except HTTPException as e:
        raise ToolError(str(e.detail)) from e


def _describe(resumes: list[Resume]) -> str:
    return ", ".join(f"{r.label} ({r.id})" for r in resumes) or "none"


def _owner_resumes():
    return select(Resume).where(Resume.user_id == OWNER_ID).order_by(Resume.tab_order, Resume.id)


async def _resume(session: AsyncSession, ref: int | str | None) -> Resume:
    resumes = list((await session.scalars(_owner_resumes())).all())
    active = [r for r in resumes if r.active]
    if ref is None:
        if len(active) == 1:
            return active[0]
        raise ToolError(f"Say which resume to use: {_describe(active)}")
    wanted = str(ref).strip()
    if wanted.isdigit() and (by_id := next((r for r in resumes if r.id == int(wanted)), None)):
        return by_id
    exact = [r for r in resumes if r.label.lower() == wanted.lower()]
    partial = [r for r in resumes if wanted.lower() in r.label.lower()]
    for candidates in (exact, partial):
        if len(candidates) == 1:
            return candidates[0]
    raise ToolError(f"No resume matches '{wanted}'. Available: {_describe(resumes)}")


async def _target_resumes(session: AsyncSession, ref: int | str | None) -> list[Resume]:
    if ref is not None:
        return [await _resume(session, ref)]
    return list((await session.scalars(_owner_resumes().where(Resume.active))).all())


async def _require_job(session: AsyncSession, job_id: int) -> Job:
    job = await job_visible_to(session, await owner(session), job_id)
    if job is None:
        raise ToolError("Job not found")
    return job


def _summary(row: JobRow, full: bool = False) -> dict[str, Any]:
    ranked = row.ranking
    out: dict[str, Any] = {
        "id": row.id,
        "company": row.company_name,
        "title": row.title,
        "location": row.location,
        "work_mode": row.work_mode,
        "salary": row.salary_text,
        "posted": (row.posted_at or row.first_seen_at).date().isoformat(),
        "status": row.status,
        "source": row.source,
        "url": row.canonical_url,
        "fit_score": ranked.fit_score if ranked else None,
        "verdict": ranked.verdict if ranked else None,
    }
    if ranked:
        out["why_it_fits"] = _clip(ranked.why_it_fits_this_resume, full, EXPLANATION_PREVIEW_CHARS)
        out["ranking_stale"] = row.ranking_stale
    return out


def _matching_verdicts(values: list[str]) -> set[str]:
    matched: set[str] = set()
    for value in (v.strip() for v in values if v.strip()):
        hits = [name for name in VERDICT_NAMES if value.lower() in name.lower()]
        if not hits:
            raise ToolError(f"Unknown verdict '{value}'. Valid verdicts: {', '.join(VERDICT_NAMES)}")
        matched.update(hits)
    return matched


def _as_utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


async def _search(
    resume_ref: int | str | None,
    *,
    limit: int,
    sort: JobSort = "fit",
    min_fit: int | None = None,
    verdicts: list[str] | None = None,
    work_mode: list[WorkMode] | None = None,
    location_scope: Literal["any", "nyc_or_remote", "nyc", "remote"] = "any",
    company: str | None = None,
    q: str | None = None,
    status: list[JobStatusValue] | None = None,
    category: list[str] | None = None,
    posted_since_days: int | None = None,
    ranked_only: bool = False,
) -> str:
    wanted_verdicts = _matching_verdicts(verdicts or [])
    async with db.sessionmaker()() as session:
        resume = await _resume(session, resume_ref)
        rows = [_to_row(*t) for t in await _rows_for_resume(session, resume)]
    if wanted_verdicts:
        rows = [r for r in rows if r.ranking and r.ranking.verdict in wanted_verdicts]
    if company:
        rows = [r for r in rows if company.lower() in r.company_name.lower()]
    if posted_since_days is not None:
        cutoff = datetime.now(UTC) - timedelta(days=posted_since_days)
        rows = [r for r in rows if _as_utc(r.posted_at or r.first_seen_at) >= cutoff]
    rows = filter_and_sort(
        rows,
        sort=sort,
        status=status or OPEN_STATUSES,
        work_mode=work_mode or [],
        category=category or [],
        min_score=min_fit,
        q=q,
        location_scope=location_scope,
        ranked_only=ranked_only,
    )
    shown = rows[: max(1, min(limit, MAX_RESULTS))]
    return _json({"resume": resume.label, "total": len(rows), "jobs": [_summary(r) for r in shown]})


@read_tool
async def sync_status() -> str:
    """Latest sync run: phase, progress, stats incl. AI usage, error, timings, and whether one is running."""
    async with db.sessionmaker()() as session:
        run = await latest_run(session)
    if run is None:
        return _json({"running": orchestrator.is_running(), "run": None})
    stats = {k: v for k, v in run.stats.items() if k != "rank_failures"}
    return _json(
        {
            "running": orchestrator.is_running(),
            "run": {
                "id": run.id,
                "status": run.status,
                "phase": run.phase,
                "progress": {"done": run.progress_done, "total": run.progress_total},
                "options": run.options,
                "stats": stats,
                "rank_failure_count": len(run.stats.get("rank_failures", [])),
                "error": run.error,
                "started_at": run.started_at,
                "finished_at": run.finished_at,
            },
        }
    )


@read_tool
async def sync_log(lines: int = 50) -> str:
    """Tail of the latest sync run's log, plus the most recent app WARNING/ERROR records."""
    count = max(1, min(lines, MAX_LOG_LINES))
    async with db.sessionmaker()() as session:
        run = await latest_run(session)
    return _json(
        {
            "run_id": run.id if run else None,
            "run_log": orchestrator.visible_log(run.log, None)[-count:] if run else [],
            "recent_problems": list(RECENT_PROBLEMS)[-count:],
        }
    )


@read_tool
async def ranking_failures(run_id: int | None = None, limit: int = 50) -> str:
    """Jobs the AI failed to rank in a sync run (latest by default): resume, job, company, title, error."""
    async with db.sessionmaker()() as session:
        run = await session.get(SyncRun, run_id) if run_id else await latest_run(session)
    if run is None:
        raise ToolError("Sync run not found" if run_id else "No sync has run yet")
    failures = run.stats.get("rank_failures", [])
    return _json(
        {
            "run_id": run.id,
            "total": run.stats.get("rank_errors", len(failures)),
            "failures": failures[: max(1, min(limit, MAX_RESULTS))],
        }
    )


@read_tool
async def list_resumes(include_inactive: bool = False) -> str:
    """Resumes with id, label, active flag, track tags, stale ranking count and source URL."""
    async with db.sessionmaker()() as session:
        query = _owner_resumes()
        if not include_inactive:
            query = query.where(Resume.active)
        resumes = [await resume_out(session, r) for r in (await session.scalars(query)).all()]
    return _json(
        {
            "resumes": [
                {
                    "id": r.id,
                    "label": r.label,
                    "active": r.active,
                    "track_tags": r.track_tags,
                    "stale_ranking_count": r.stale_ranking_count,
                    "source_url": r.source_url,
                }
                for r in resumes
            ]
        }
    )


@read_tool
async def list_providers() -> str:
    """AI providers (API keys masked) and which one is active."""
    async with db.sessionmaker()() as session:
        rows = (
            await session.scalars(select(Provider).where(Provider.user_id == OWNER_ID).order_by(Provider.id))
        ).all()
    return _json(
        {
            "active": next((r.name for r in rows if r.is_active), None),
            "providers": [provider_out(r).model_dump() for r in rows],
        }
    )


@read_tool
async def list_watchlists() -> str:
    """Watchlist companies grouped by category, with job counts and board verification status."""
    async with db.sessionmaker()() as session:
        subscriptions = (await session.execute(subscriptions_query(OWNER_ID))).all()
        rows = await company_rows(session, list(subscriptions))
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row.category, []).append(_company_summary(row))
    return _json({"categories": grouped})


def _company_summary(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "ats_type": row.ats_type,
        "slug": row.slug,
        "careers_url": row.careers_url,
        "enabled": row.enabled,
        "verify_status": row.verify_status,
        "verify_note": row.verify_note,
        "job_count": row.job_count,
    }


@read_tool
async def job_detail(job_id: int, resume: int | str | None = None, full: bool = False) -> str:
    """One job as ranked for a resume: explanation, pay check, watchouts. full=true disables truncation."""
    async with db.sessionmaker()() as session:
        target = await _resume(session, resume)
        with _api_errors():
            row = await _detail(session, target, job_id)
    out = _summary(row, full)
    out.update(
        resume=target.label,
        salary_min=row.salary_min,
        salary_max=row.salary_max,
        tech_keywords=row.tech_keywords,
        prefilter_passed=row.prefilter_passed,
        prefilter_reason=row.prefilter_reason,
        description=_clip(row.description, full, DESCRIPTION_PREVIEW_CHARS),
    )
    if row.ranking:
        out.update(
            comp_reality_check=_clip(row.ranking.comp_reality_check, full, EXPLANATION_PREVIEW_CHARS),
            watchouts=row.ranking.missing_or_watchouts,
        )
        if full:
            out["buzzword_decode"] = [b.model_dump() for b in row.ranking.buzzword_decode]
    return _json(out)


@read_tool
async def top_matches(resume: int | str | None = None, limit: int = 10, verdict: str | None = None) -> str:
    """Highest-fit ranked jobs for a resume (id or label), skipping dismissed ones. verdict e.g. 'strong'."""
    return await _search(resume, limit=limit, verdicts=[verdict] if verdict else None, ranked_only=True)


@read_tool
async def get_matches_based_on_criteria(
    resume: int | str | None = None,
    min_fit: int | None = None,
    verdict: list[str] | None = None,
    work_mode: list[WorkMode] | None = None,
    location_scope: Literal["any", "nyc_or_remote", "nyc", "remote"] = "any",
    company: str | None = None,
    q: str | None = None,
    status: list[JobStatusValue] | None = None,
    category: list[str] | None = None,
    posted_since_days: int | None = None,
    sort: JobSort = "fit",
    limit: int = 25,
) -> str:
    """Search a resume's jobs. verdict matches by name fragment ('strong', 'stretch'); company is a substring.
    status defaults to everything except dismissed."""
    return await _search(
        resume,
        limit=limit,
        sort=sort,
        min_fit=min_fit,
        verdicts=verdict,
        work_mode=work_mode,
        location_scope=location_scope,
        company=company,
        q=q,
        status=status,
        category=category,
        posted_since_days=posted_since_days,
    )


async def _apply_status(
    job_id: int, resume: int | str | None, status: JobStatusValue, note: str | None
) -> str:
    async with db.sessionmaker()() as session:
        await _require_job(session, job_id)
        targets = await _target_resumes(session, resume)
        for target in targets:
            await set_status(session, target.id, job_id, status, note)
    return _json({"job_id": job_id, "status": status, "resumes": [r.label for r in targets]})


@write_tool
async def dismiss_job(job_id: int, resume: int | str | None = None, reason: str | None = None) -> str:
    """Dismiss a job for one resume, or for all active resumes when none is given. Reversible."""
    return await _apply_status(job_id, resume, JobStatusValue.dismissed, reason[:300] if reason else None)


@write_tool
async def set_job_status(job_id: int, status: JobStatusValue, resume: int | str | None = None) -> str:
    """Set unreviewed/saved/applied/dismissed for one resume, or for all active resumes when none is given."""
    return await _apply_status(job_id, resume, status, None)


@write_tool
async def rate_job(
    job_id: int, rating: JobFeedback | None, comment: str | None = None, resume: int | str | None = None
) -> str:
    """Thumbs up/down a job (null clears it) for one resume, or all active resumes when none is given.
    Ratings are distilled into learned preferences that shape future scores; status is unaffected."""
    async with db.sessionmaker()() as session:
        await _require_job(session, job_id)
        targets = await _target_resumes(session, resume)
        for target in targets:
            await set_feedback(session, target.id, job_id, rating, comment[:500] if comment else None)
    return _json({"job_id": job_id, "rating": rating, "resumes": [r.label for r in targets]})


async def _posting_for(
    url: str | None, title: str | None, company: str | None, description: str | None, location: str | None
) -> RawPosting:
    if url:
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                page = await tools.fetch_bytes(client, url, get_settings().fetch_allowed_host_ports)
        except tools.BlockedURLError as e:
            raise ToolError(f"Blocked URL: {e}") from e
        except (tools.FetchError, TimeoutError) as e:
            raise ToolError(f"Could not fetch {url}: {e or 'timed out'}") from e
        if postings := extract_job_postings(page.text, "manual", url, company or "Unknown"):
            return postings[0]
    missing = [n for n, v in (("title", title), ("company", company), ("description", description)) if not v]
    if missing:
        where = "No JobPosting JSON-LD found at that URL; " if url else ""
        raise ToolError(f"{where}provide {', '.join(missing)} (and a url if you have one).")
    identity = hashlib.sha1(f"{company}|{title}|{location}".lower().encode()).hexdigest()[:16]
    return RawPosting(
        source="manual",
        company_name=company,
        title=title,
        url=url or f"manual:{identity}",
        location=location or "",
        description=description,
    )


async def _stored_job(session: AsyncSession, posting: RawPosting) -> Job | None:
    normalized = normalize(posting)
    by_url = select(Job).where(Job.canonical_url == normalized.canonical_url)
    by_identity = select(Job).where(
        func.lower(Job.company_name) == normalized.company_name.lower(),
        Job.normalized_title == normalized.normalized_title,
        Job.location == normalized.location,
    )
    return await session.scalar(by_url) or await session.scalar(by_identity)


@write_tool
async def add_job(
    url: str | None = None,
    title: str | None = None,
    company: str | None = None,
    description: str | None = None,
    location: str | None = None,
    rank_now: bool = False,
    resume: int | str | None = None,
) -> str:
    """Add a job from a URL (needs JSON-LD JobPosting data) or from title, company and description.
    It bypasses the prefilter. rank_now ranks it with the active AI provider, which spends credit."""
    posting = await _posting_for(url, title, company, description, location)
    async with db.sessionmaker()() as session:
        settings = await load_app_settings(session, OWNER_ID)
        stats = await ingest.upsert_postings(session, None, [posting], discovered_for=OWNER_ID)
        job = await _stored_job(session, posting)
        if job is None:
            raise ToolError("The job could not be stored; see the server log.")
        await set_override(session, OWNER_ID, job.id, True)
        out: dict[str, Any] = {
            "job_id": job.id,
            "created": stats.inserted > 0,
            "title": job.title,
            "company": job.company_name,
            "url": job.canonical_url,
        }
        if rank_now:
            out.update(await _rank_now(session, job, resume, settings.comp_baseline))
    return _json(out)


async def _rank_now(session: AsyncSession, job: Job, resume: int | str | None, comp_baseline: int) -> dict:
    row = await active_provider_row(session, OWNER_ID)
    if row is None:
        raise ToolError("No active AI provider is configured, so the job cannot be ranked.")
    provider = build_provider(provider_config(row))
    ranked, errors = [], []
    for target in await _target_resumes(session, resume):
        try:
            result = await ranking.rank_job(session, provider, target, job, comp_baseline)
        except ranking.RankingError as e:
            errors.append({"resume": target.label, "error": str(e)[:200]})
            continue
        ranked.append({"resume": target.label, "fit_score": result.fit_score, "verdict": result.verdict})
    note = f"Spent {provider.usage['calls']} AI call(s) of provider credit."
    return {"ranked": ranked, **({"rank_errors": errors} if errors else {}), "note": note}


def _letter_payload(letter: Any) -> dict[str, Any]:
    if letter is None:
        return {"status": "none"}
    payload: dict[str, Any] = {"status": letter.status, "edited": letter.edited, "stale": letter.stale}
    if letter.status == "ready":
        payload["letter"] = letter.body
    if letter.status == "failed":
        payload["error"] = letter.error
    return payload


@read_tool
async def get_cover_letter(job_id: int, resume: int | str | None = None) -> str:
    """The saved cover letter for a job and resume, or status none. Free: never calls the AI."""
    async with db.sessionmaker()() as session:
        target = await _resume(session, resume)
        await _require_job(session, job_id)
        return _json(_letter_payload(await get_letter(session, await owner(session), target.id, job_id)))


@write_tool
async def generate_cover_letter(
    job_id: int, resume: int | str | None = None, instructions: str | None = None, force: bool = False
) -> str:
    """Write a cover letter for a job from one resume, replacing any saved letter. A letter the user
    edited by hand is kept unless force=true. Spends AI credit. Waits up to 60 s, then returns status
    pending; poll get_cover_letter."""
    async with db.sessionmaker()() as session:
        resume_id = (await _resume(session, resume)).id
        await _require_job(session, job_id)
        me = await owner(session)
        existing = await get_letter(session, me, resume_id, job_id)
        if existing is not None and existing.edited and not force:
            raise ToolError("The saved letter has hand edits; pass force=true to replace them.")
        with _api_errors():
            await start_letter(session, me, resume_id, job_id, instructions, force=True)
        deadline = asyncio.get_running_loop().time() + COVER_LETTER_WAIT_SECONDS
        while True:
            await session.rollback()
            letter = await get_letter(session, me, resume_id, job_id)
            if letter.status != "pending" or asyncio.get_running_loop().time() >= deadline:
                break
            await asyncio.sleep(COVER_LETTER_POLL_SECONDS)
    payload = _letter_payload(letter)
    payload["note"] = (
        "Spent AI credit on this generation."
        if letter.status != "pending"
        else "Still writing and spending AI credit; call get_cover_letter in a minute."
    )
    return _json(payload)


@write_tool
async def add_to_watchlist(
    name: str,
    category: str,
    ats_type: Literal["greenhouse", "ashby", "lever", "custom", "hn", "builtin"] | None = None,
    slug: str | None = None,
    careers_url: str | None = None,
) -> str:
    """Add a company to the watchlist and verify its board right away. An existing company (same name or
    board) is followed unchanged. Give ats_type and slug for greenhouse/ashby/lever, or a careers_url."""
    if ats_type is None:
        if slug or not careers_url:
            raise ToolError("Give ats_type with slug (greenhouse, ashby or lever), or a careers_url.")
        ats_type = "custom"
    async with db.sessionmaker()() as session:
        existing = await session.scalar(select(Company).where(func.lower(Company.name) == name.lower()))
        if existing is None and slug:
            existing = await session.scalar(
                select(Company).where(Company.ats_type == ats_type, Company.slug == slug)
            )
        created = existing is None
        if existing is None:
            body = CompanyCreate(
                name=name, category=category, ats_type=ats_type, slug=slug, careers_url=careers_url
            )
            company, sub = await add_company(session, OWNER_ID, body)
            async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
                await ingest.verify_companies(session, client, [company.id])
            await session.refresh(company)
        else:
            company = existing
            sub = await session.get(UserCompany, (OWNER_ID, company.id))
            if sub is None:
                sub = await subscribe(session, OWNER_ID, company, category, None, True)
                await session.commit()
        [row] = await company_rows(session, [(company, sub)])
    return _json({"created": created, **_company_summary(row), "category": row.category})


@write_tool
async def start_sync(
    scrape: bool = True,
    discover: bool = True,
    rank: bool = True,
    resume: int | str | None = None,
    force: bool = False,
) -> str:
    """Start a sync. With rank or discover it first checks AI provider credit; force=true skips that check."""
    async with db.sessionmaker()() as session:
        resume_ids = [(await _resume(session, resume)).id] if resume is not None else None
    request = SyncRequest(scrape=scrape, discover=discover, rank=rank, resume_ids=resume_ids)
    try:
        run = await orchestrator.start(request, force=force, user_id=OWNER_ID)
    except orchestrator.SyncAlreadyRunning as e:
        async with db.sessionmaker()() as session:
            current = await latest_run(session)
        progress = (
            f" Phase {current.phase}, {current.progress_done}/{current.progress_total}." if current else ""
        )
        raise ToolError(f"{e}.{progress}") from e
    except orchestrator.InsufficientCredits as e:
        raise ToolError(f"{e} Pass force=true to start anyway.") from e
    return _json({"run_id": run.id, "status": run.status, "options": run.options})


@write_tool
async def cancel_sync() -> str:
    """Cancel the sync that is currently running."""
    async with db.sessionmaker()() as session:
        run = await latest_run(session)
    if run is None or run.status != "running" or not orchestrator.is_running():
        raise ToolError("No sync is running.")
    orchestrator.cancel(run.id)
    return _json({"run_id": run.id, "cancel_requested": True})


class BearerGuard:
    """Rejects requests without the shared bearer token; Cloudflare Access is the outer layer."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            scheme, _, credential = Headers(scope=scope).get("authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not hmac.compare_digest(credential.encode(), self.token):
                denied = Response("Unauthorized", status_code=401, headers={"WWW-Authenticate": "Bearer"})
                await denied(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _transport_security(hosts: list[str]) -> TransportSecuritySettings:
    if "*" in hosts:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return TransportSecuritySettings(
        allowed_hosts=[variant for host in hosts for variant in (host, f"{host}:*")],
        allowed_origins=[f"{scheme}://{host}" for host in hosts for scheme in ("https", "http")],
    )


def mount(app: FastAPI) -> None:
    """Serve the tools at /mcp; the caller must run `app.state.mcp_session_manager` in its lifespan."""
    settings = get_settings()
    inner = mcp.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=_transport_security(settings.allowed_host_list),
    )
    app.state.mcp_session_manager = mcp.session_manager
    endpoint: ASGIApp = BearerGuard(inner, settings.mcp_token) if settings.mcp_token else inner
    if settings.access_enabled and not settings.mcp_token:
        # Tools act as the owner, so behind Access every family member would otherwise get owner rights.
        endpoint = Response("MCP is disabled: set ROLERADAR_MCP_TOKEN to enable it", status_code=503)
    app.router.routes.append(Route("/mcp", endpoint=endpoint))
