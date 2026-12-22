import asyncio
import logging
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import case, select, update

from roleradar import db, ingest, push, ranking
from roleradar.ai import discovery
from roleradar.ai.providers import LLMProvider, build_provider
from roleradar.ai.providers.common import ProviderFatalError
from roleradar.api.companies import find_board
from roleradar.api.deps import (
    active_provider_row,
    load_app_settings,
    provider_config,
    task_config,
    task_model,
)
from roleradar.api.resumes import refresh_from_source
from roleradar.config import get_settings
from roleradar.ingest.scrape import AGGREGATOR_ATS_TYPES
from roleradar.models import (
    OWNER_ID,
    AppSetting,
    Company,
    Job,
    JobStatus,
    JobStatusValue,
    Ranking,
    Resume,
    SyncRun,
    User,
    UserCompany,
    VerifyStatus,
)
from roleradar.ownership import filter_join, passes_filter, visible_jobs
from roleradar.ranking import preferences, review
from roleradar.ranking.prompt import _plain_description
from roleradar.schemas import AppSettingsOut, SyncRequest

log = logging.getLogger(__name__)
SCRAPE_CONCURRENCY = 6
LOG_TAIL = 200
RANK_ROUND = 25
MAX_RANK_FAILURES = 200
MAX_RANK_ERROR_CHARS = 200
MIN_DESCRIPTION_CHARS = 200
AI_DISCOVERED_CATEGORY = "AI Discovered"
SEEDED_KEY = "watchlist_seeded"
LOG_TAG = "@"
# No user has id 0, so lines tagged with it reach admins only.
ADMINS_ONLY = 0

_current: tuple[int, asyncio.Task] | None = None
_background: set[asyncio.Task] = set()
_start_lock = asyncio.Lock()


class SyncAlreadyRunning(Exception):
    pass


class InsufficientCredits(Exception):
    """The active AI provider has no usable credit; the message says what to do about it."""


class SyncAborted(Exception):
    """A failure with a message fit for the user; logged without a traceback."""


class _Progress:
    """In-memory progress is authoritative; the DB row is a snapshot flushed by one writer at a time."""

    def __init__(self, run_id: int):
        self.run_id = run_id
        self.fields: dict = {}
        self.stats: dict[str, Any] = {}
        self.log: list[str] = []
        self._flush_lock = asyncio.Lock()
        self._started = time.monotonic()
        self._phase = "queued"
        # Lines written while set are tagged so only that user and admins see them.
        self.user_id: int | None = None
        self.scheduled = False

    async def update(self, message: str | None = None, **fields) -> None:
        phase = fields.get("phase")
        if phase and phase != self._phase:
            log.info(
                "sync %s phase %s -> %s after %.1fs",
                self.run_id,
                self._phase,
                phase,
                time.monotonic() - self._started,
            )
            self._phase = phase
        if message:
            log.info("sync %s: %s", self.run_id, message)
            line = f"{datetime.now(UTC).strftime('%H:%M:%S')} {message}"
            if self.user_id is not None:
                line = f"{LOG_TAG}{self.user_id} {line}"
            self.log = [*self.log, line][-LOG_TAIL:]
        self.fields.update(fields)
        await self._flush()

    def note_rank_failure(self, resume_id: int, job: Job, error: str | None) -> None:
        failures = self.stats.setdefault("rank_failures", [])
        if len(failures) < MAX_RANK_FAILURES:
            failures.append(
                {
                    "resume_id": resume_id,
                    "job_id": job.id,
                    "company": job.company_name,
                    "title": job.title,
                    "error": (error or "")[:MAX_RANK_ERROR_CHARS],
                }
            )

    async def bump_stats(self, **deltas: int) -> None:
        for k, v in deltas.items():
            self.stats[k] = self.stats.get(k, 0) + v
        await self._flush()

    async def _flush(self) -> None:
        async with self._flush_lock, db.sessionmaker()() as session:
            run = await session.get(SyncRun, self.run_id)
            if run is None:
                return
            for k, v in self.fields.items():
                setattr(run, k, v)
            run.stats, run.log = dict(self.stats), list(self.log)
            await session.commit()


def visible_log(lines: list[str], viewer: User | None) -> list[str]:
    """Untagged lines plus the viewer's own; admins and the system (None) see every line."""
    shown = []
    for line in lines:
        tag, _, rest = line.partition(" ") if line.startswith(LOG_TAG) else ("", "", line)
        if tag and viewer is not None and not viewer.is_admin and tag != f"{LOG_TAG}{viewer.id}":
            continue
        shown.append(rest)
    return shown


def _spawn(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)
    return task


def is_running() -> bool:
    return _current is not None and not _current[1].done()


async def _require_credit(user_id: int) -> None:
    async with db.sessionmaker()() as session:
        row = await active_provider_row(session, user_id)
        minimum = (await load_app_settings(session, user_id)).min_credit_usd
    if row is None:
        return
    try:
        status = await build_provider(provider_config(row)).check_credits()
    except Exception:
        log.warning("credit check for provider %r failed; starting the sync anyway", row.name, exc_info=True)
        return
    if not status.ok:
        raise InsufficientCredits(f"{row.name}: {status.detail}. Fix the provider or run a scrape-only sync.")
    if status.balance_usd is not None and status.balance_usd < minimum:
        raise InsufficientCredits(
            f"{row.name} balance is ${status.balance_usd:.2f}, below the ${minimum:.2f} minimum. "
            "Add credits or run a scrape-only sync."
        )


async def start(request: SyncRequest, force: bool = False, user_id: int | None = OWNER_ID) -> SyncRun:
    """A user's sync covers their resumes and companies; user_id None is a scheduled run over every user."""
    global _current
    async with _start_lock:
        if is_running():
            raise SyncAlreadyRunning(f"Sync run {_current[0]} is already in progress")
        if not force and user_id is not None and (request.rank or request.discover):
            await _require_credit(user_id)
        async with db.sessionmaker()() as session:
            run = SyncRun(
                user_id=user_id,
                options=request.model_dump(),
                status="running",
                phase="queued",
                stats={},
                log=[],
            )
            session.add(run)
            await session.commit()
        _current = (run.id, _spawn(_run(run.id, request)))
    return run


def cancel(run_id: int) -> None:
    if _current is not None and _current[0] == run_id and not _current[1].done():
        _current[1].cancel()


async def recover_interrupted() -> None:
    async with db.sessionmaker()() as session:
        await session.execute(
            update(SyncRun)
            .where(SyncRun.status == "running")
            .values(status="failed", error="Interrupted by server restart", finished_at=datetime.now(UTC))
        )
        await session.commit()


async def on_startup() -> None:
    if not get_settings().seed_watchlist:
        return
    async with db.sessionmaker()() as session:
        if await session.get(AppSetting, SEEDED_KEY) is not None:
            return
        inserted = await ingest.seed_watchlist(session, OWNER_ID)
        session.add(AppSetting(key=SEEDED_KEY, value={"inserted": inserted}))
        await session.commit()
    if inserted:
        log.info("seeded %d watchlist companies", inserted)
    if inserted and not get_settings().skip_seed_verification:
        _spawn(_verify_all())


async def _verify_all() -> None:
    try:
        async with (
            db.sessionmaker()() as session,
            httpx.AsyncClient(timeout=20, follow_redirects=True) as client,
        ):
            log.info("watchlist verification: %s", await ingest.verify_companies(session, client))
    except Exception:
        log.exception("watchlist verification failed")


def usage_line(usage: dict[str, int]) -> str:
    calls, searched = usage["calls"], usage["web_search_calls"]
    tokens = (usage["input_tokens"], usage["output_tokens"])
    scale, suffix = next(
        ((size, unit) for size, unit in ((1_000_000, "M"), (1_000, "k")) if max(tokens) >= size), (1, "")
    )
    input_tokens, output_tokens = (f"{n / scale:.1f}{suffix}" if suffix else str(n) for n in tokens)
    return (
        f"AI usage: {calls} call{'' if calls == 1 else 's'}"
        f"{f' ({searched} with web search)' if searched else ''}, "
        f"{input_tokens} input / {output_tokens} output tokens"
    )


USAGE_KEYS = ("calls", "input_tokens", "output_tokens", "web_search_calls")


async def _finish(progress: _Progress, providers: list[LLMProvider], message: str, **fields) -> None:
    """Close the run; the AI usage line goes last so it is the final entry of the visible log."""
    usage = {key: sum(p.usage[key] for p in providers) for key in USAGE_KEYS}
    if not usage["calls"]:
        await progress.update(message, **fields)
        return
    progress.stats["ai_usage"] = usage
    await progress.update(message)
    progress.user_id = ADMINS_ONLY if progress.scheduled else None
    await progress.update(usage_line(usage), **fields)


def _hours_since(moment: datetime | None) -> float | None:
    if moment is None:
        return None
    aware = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    return (datetime.now(UTC) - aware).total_seconds() / 3600


async def _record_discovery_run(user_id: int) -> None:
    async with db.sessionmaker()() as session:
        (await session.get(User, user_id)).last_discovery_at = datetime.now(UTC)
        await session.commit()


async def _run(run_id: int, request: SyncRequest) -> None:
    progress = _Progress(run_id)
    run_started_at = datetime.now(UTC)
    providers: list[LLMProvider] = []
    failures: dict[int, str] = {}
    log.info("sync %s started options=%s", run_id, request.model_dump())
    try:
        async with db.sessionmaker()() as session:
            run = await session.get(SyncRun, run_id)
            trigger = run.user_id if run else None
            progress.scheduled = trigger is None
            users = (
                [trigger]
                if trigger is not None
                else list(await session.scalars(select(User.id).order_by(User.id)))
            )
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            # Shared work in a scheduled run names other users' resumes and boards.
            progress.user_id = ADMINS_ONLY if progress.scheduled else None
            await _refresh_url_resumes(progress, client, request.resume_ids, users)
            if request.scrape:
                await _scrape(progress, client, request.company_ids, trigger)
                await _refilter(progress)
            progress.user_id = None
            for user_id in users:
                progress.user_id = user_id
                try:
                    await _sync_user(
                        progress, client, user_id, request, run_started_at, providers, trigger is None
                    )
                except SyncAborted as e:
                    if trigger is not None:
                        raise
                    # A scheduled run moves on to the next user; their failure stays theirs.
                    log.warning("sync %s stopped for user %s: %s", run_id, user_id, e)
                    await progress.update(f"Stopped: {e}")
                    failures[user_id] = str(e)
                finally:
                    progress.user_id = None

        if failures:
            error = "; ".join(failures.values())
            log.error("sync %s failed: %s stats=%s", run_id, error, progress.stats)
            progress.stats["user_errors"] = {str(user_id): e for user_id, e in failures.items()}
            progress.user_id = ADMINS_ONLY
            await _finish(
                progress,
                providers,
                f"Sync finished; stopped early for {len(failures)} account(s)",
                status="failed",
                phase="done",
                error=error,
                finished_at=datetime.now(UTC),
            )
            return
        await _finish(
            progress,
            providers,
            "Sync complete",
            status="succeeded",
            phase="done",
            finished_at=datetime.now(UTC),
        )
        log.info("sync %s finished status=succeeded stats=%s", run_id, progress.stats)
    except asyncio.CancelledError:
        progress.user_id = None
        await _finish(
            progress, providers, "Cancelled", status="cancelled", phase="done", finished_at=datetime.now(UTC)
        )
        log.info("sync %s finished status=cancelled stats=%s", run_id, progress.stats)
        raise
    except Exception as e:
        progress.user_id = ADMINS_ONLY if progress.scheduled else None
        if isinstance(e, SyncAborted):
            log.error("sync %s failed: %s stats=%s", run_id, e, progress.stats)
        else:
            log.exception("sync %s failed stats=%s", run_id, progress.stats)
        await _finish(
            progress,
            providers,
            f"Failed: {e}",
            status="failed",
            phase="done",
            error=str(e),
            finished_at=datetime.now(UTC),
        )


async def _sync_user(
    progress: _Progress,
    client,
    user_id: int,
    request: SyncRequest,
    run_started_at: datetime,
    providers: list[LLMProvider],
    scheduled: bool,
) -> None:
    """Discover, rank and review with this user's provider and settings, then notify their devices."""
    async with db.sessionmaker()() as session:
        app_settings = await load_app_settings(session, user_id)
        provider_row = await active_provider_row(session, user_id)
        provider = build_provider(provider_config(provider_row)) if provider_row else None
        rank_provider, review_provider = provider, None
        if provider_row:
            if task_model(provider_row, "rank") != provider_row.model:
                rank_provider = build_provider(task_config(provider_row, "rank"))
            if review_config := task_config(provider_row, "review"):
                review_provider = build_provider(review_config)
        distinct = {id(p): p for p in (provider, rank_provider, review_provider) if p is not None}
        providers.extend(p for p in distinct.values() if all(p is not known for known in providers))
        resumes = await _target_resumes(session, request.resume_ids, [user_id])
        last_discovery = (await session.get(User, user_id)).last_discovery_at
    if scheduled and resumes and provider is not None and (request.rank or request.discover):
        try:
            await _require_credit(user_id)
        except InsufficientCredits as e:
            log.warning("scheduled sync skips AI work for user %s: %s", user_id, e)
            await progress.update(f"AI work skipped: {e}")
            return

    if request.discover and app_settings.discovery_enabled:
        hours_ago = _hours_since(last_discovery)
        if provider is None:
            await progress.update("AI discovery skipped: no active AI provider")
        elif hours_ago is not None and hours_ago < app_settings.discovery_interval_hours:
            await progress.update(f"AI discovery skipped (last ran {int(hours_ago)}h ago)")
        else:
            await _discover(progress, client, provider, resumes, app_settings, user_id)
    if request.rank:
        if provider is None:
            await progress.update("Ranking skipped: no active AI provider")
        else:
            await _rank(
                progress,
                rank_provider,
                provider_row.type,
                task_model(provider_row, "rank"),
                resumes,
                app_settings,
                review_provider,
            )
    await _notify_new_matches(user_id, app_settings, run_started_at)


async def _notify_new_matches(user_id: int, app_settings: AppSettingsOut, run_started_at: datetime) -> None:
    if app_settings.notify_min_fit is None:
        return
    try:
        async with db.sessionmaker()() as session:
            if await push.has_subscriptions(session, user_id):
                await push.notify_new_matches(session, user_id, run_started_at, app_settings.notify_min_fit)
    except Exception:
        log.exception("push notification failed")


async def _refresh_url_resumes(
    progress: _Progress, client, resume_ids: list[int] | None, user_ids: list[int]
) -> None:
    async with db.sessionmaker()() as session:
        targets = [r for r in await _target_resumes(session, resume_ids, user_ids) if r.source_url]
        if not targets:
            return
        await progress.update(f"Refreshing {len(targets)} resume(s) from their URLs", phase="resumes")
        shared_tag = progress.user_id
        for resume in targets:
            label = resume.label
            progress.user_id = resume.user_id
            try:
                if await refresh_from_source(session, client, resume):
                    await progress.update(f"Resume {label} updated from {resume.source_url}")
            except Exception as e:  # noqa: BLE001 - an unreachable resume host must not fail the sync
                await session.rollback()
                log.warning("refreshing resume %s failed: %s", label, e)
                await progress.update(f"Resume {label}: refresh failed ({e}); keeping the stored copy")
        progress.user_id = shared_tag


async def _target_resumes(session, resume_ids: list[int] | None, user_ids: list[int]) -> list[Resume]:
    q = select(Resume).where(Resume.active, Resume.user_id.in_(user_ids)).order_by(Resume.tab_order)
    if resume_ids:
        q = q.where(Resume.id.in_(resume_ids))
    return list((await session.execute(q)).scalars())


async def _scrape(progress: _Progress, client, company_ids, user_id: int | None) -> None:
    """Scrape the user's enabled companies, or the union of everyone's for a scheduled run."""
    async with db.sessionmaker()() as session:
        q = (
            select(Company)
            .join(UserCompany, UserCompany.company_id == Company.id)
            .where(UserCompany.enabled, Company.verify_status != VerifyStatus.failed)
            .distinct()
        )
        if user_id is not None:
            q = q.where(UserCompany.user_id == user_id)
        if company_ids:
            q = q.where(Company.id.in_(company_ids))
        company_ids = [c.id for c in (await session.execute(q)).scalars()]

    await progress.update(
        f"Scraping {len(company_ids)} sources",
        phase="scraping",
        progress_done=0,
        progress_total=len(company_ids),
    )
    sem = asyncio.Semaphore(SCRAPE_CONCURRENCY)
    done = 0

    async def scrape_one(company_id: int) -> None:
        nonlocal done
        name = f"company {company_id}"
        try:
            async with sem, db.sessionmaker()() as session:
                company = await session.get(Company, company_id)
                name = company.name
                stats = await ingest.scrape_company(session, client, company)
            await progress.bump_stats(
                jobs_inserted=stats.inserted, jobs_updated=stats.updated, posting_errors=stats.errors
            )
            message = f"{name}: +{stats.inserted} new, {stats.updated} updated"
            if stats.errors:
                message += f", {stats.errors} postings failed (see server log)"
        except Exception as e:  # noqa: BLE001 - one bad board must not stop the sync
            await progress.bump_stats(scrape_errors=1)
            message = f"{name}: scrape failed ({type(e).__name__}: {str(e)[:200]})"
        done += 1
        await progress.update(message, progress_done=done)

    await asyncio.gather(*(scrape_one(cid) for cid in company_ids), return_exceptions=True)


async def _refilter(progress: _Progress) -> None:
    await progress.update("Applying prefilters", phase="filtering")
    async with db.sessionmaker()() as session:
        excluded = await ingest.refilter_all(session)
    shared_tag = progress.user_id
    for user_id, count in excluded.items():
        progress.user_id = user_id
        await progress.update(f"Prefilter excluded {count} jobs (overridable)")
    progress.user_id = shared_tag


async def _discover(
    progress, client, provider: LLMProvider, resumes: list[Resume], app_settings, user_id: int
) -> None:
    await progress.update("AI discovery", phase="discovering", progress_done=0, progress_total=len(resumes))
    succeeded = 0
    for i, resume in enumerate(resumes, start=1):
        try:
            async with db.sessionmaker()() as session:
                followed = select(UserCompany.company_id).where(UserCompany.user_id == user_id)
                companies = list(
                    (await session.execute(select(Company).where(Company.id.in_(followed)))).scalars()
                )
                result = await discovery.discover(provider, resume, companies, app_settings, client)
                stats = await ingest.upsert_postings(session, None, result.postings, discovered_for=user_id)
                added_boards = await _apply_board_suggestions(session, result.board_suggestions, user_id)
            await progress.bump_stats(discovered_jobs=stats.inserted, discovered_boards=added_boards)
            message = f"[{resume.label}] discovered {stats.inserted} new roles, {added_boards} boards"
            succeeded += 1
        except ProviderFatalError as e:
            await progress.bump_stats(discovery_errors=1)
            raise SyncAborted(f"AI discovery stopped: {e}") from e
        except Exception as e:  # noqa: BLE001
            await progress.bump_stats(discovery_errors=1)
            log.exception("discovery failed for user %s resume %s", user_id, resume.id)
            message = f"[{resume.label}] discovery failed ({type(e).__name__}: {e})"
        await progress.update(message, progress_done=i)
    if succeeded:
        await _record_discovery_run(user_id)


async def _apply_board_suggestions(session, suggestions: list[dict], user_id: int) -> int:
    """Add the suggested boards and subscribe the user; only admins may repoint an existing shared board."""
    is_admin = (await session.get(User, user_id)).is_admin
    by_name = {c.name.lower(): c for c in (await session.execute(select(Company))).scalars()}
    followed = set(
        await session.scalars(select(UserCompany.company_id).where(UserCompany.user_id == user_id))
    )
    added = 0
    for s in suggestions:
        name, ats_type = (s.get("name") or "").strip(), s.get("ats_type")
        if not name or ats_type not in {"greenhouse", "ashby", "lever", "custom"}:
            continue
        category = s.get("category") or AI_DISCOVERED_CATEGORY
        existing = by_name.get(name.lower()) or await find_board(
            session, ats_type, s.get("slug"), s.get("careers_url")
        )
        broken = existing is not None and existing.verify_status in (
            VerifyStatus.needs_discovery,
            VerifyStatus.failed,
        )
        if broken and not is_admin:
            existing = await find_board(session, ats_type, s.get("slug"), s.get("careers_url"))
            broken = False
        if existing is None:
            existing = Company(
                name=name,
                category=category,
                ats_type=ats_type,
                slug=s.get("slug"),
                careers_url=s.get("careers_url"),
                verify_status=VerifyStatus.unverified,
            )
            session.add(existing)
            await session.flush()
            by_name.setdefault(name.lower(), existing)
            added += 1
        elif broken:
            existing.ats_type, existing.slug = ats_type, s.get("slug") or existing.slug
            existing.careers_url = s.get("careers_url") or existing.careers_url
            existing.verify_status, existing.verify_note = VerifyStatus.unverified, "Updated by AI discovery"
            added += 1
        elif existing.id in followed:
            continue
        else:
            added += 1
        if existing.id not in followed:
            session.add(UserCompany(user_id=user_id, company_id=existing.id, category=category))
            followed.add(existing.id)
    await session.commit()
    return added


@dataclass
class _RankSelection:
    jobs: list[Job]
    eligible: int
    already_ranked: int
    undescribed_ids: set[int]
    tiers: Counter[int] = field(default_factory=Counter)


def _has_description(job: Job) -> bool:
    return len(_plain_description(job.description or "").strip()) >= MIN_DESCRIPTION_CHARS


def _interleave_by_company(
    rows: list[tuple[Job, int]], rescore_first: set[int] = frozenset()
) -> list[tuple[Job, int]]:
    """Tier order (within a tier, jobs in rescore_first lead), then round-robin across companies so one
    prolific board cannot fill the cap."""
    groups: dict[tuple[int, bool, str], list[Job]] = {}
    for job, tier in rows:
        groups.setdefault((tier, job.id not in rescore_first, job.company_name.lower()), []).append(job)
    for jobs in groups.values():
        jobs.sort(key=lambda j: j.id)
        jobs.sort(key=lambda j: (j.posted_at is not None, j.posted_at), reverse=True)
        jobs.sort(key=lambda j: j.first_seen_at, reverse=True)
    ordered = []
    for band in sorted({key[:2] for key in groups}):
        companies = [groups[key] for key in sorted(k for k in groups if k[:2] == band)]
        for depth in range(max(len(jobs) for jobs in companies)):
            ordered += [(jobs[depth], band[0]) for jobs in companies if depth < len(jobs)]
    return ordered


async def _select_for_rank(
    session, resume: Resume, provider: str, model: str, comp_baseline: int, limit: int
) -> _RankSelection:
    owner = await session.get(User, resume.user_id)
    ranked = set(
        (
            await session.execute(
                select(Ranking.job_id, Ranking.job_hash).where(
                    Ranking.resume_id == resume.id,
                    Ranking.resume_hash == ranking.profile_hash(resume, comp_baseline),
                    Ranking.provider == provider,
                    Ranking.model == model,
                )
            )
        ).tuples()
    )
    dismissed = select(JobStatus.job_id).where(
        JobStatus.resume_id == resume.id, JobStatus.status == JobStatusValue.dismissed
    )
    tier = case(
        (Job.company_id.is_(None), 3),
        (Company.ats_type.in_(AGGREGATOR_ATS_TYPES), 3),
        (UserCompany.priority == "low", 4),
        (UserCompany.category == AI_DISCOVERED_CATEGORY, 2),
        (UserCompany.priority == "high", 0),
        else_=1,
    ).label("tier")
    candidates = (
        await session.execute(
            select(Job, tier)
            .outerjoin(Company, Job.company_id == Company.id)
            .outerjoin(
                UserCompany, (UserCompany.company_id == Job.company_id) & (UserCompany.user_id == owner.id)
            )
            .outerjoin(*filter_join(owner.id))
            .where(visible_jobs(owner), passes_filter())
            .where(Job.id.not_in(dismissed))
            .order_by(tier, Job.first_seen_at.desc(), Job.id)
        )
    ).all()
    unranked = [(job, t) for job, t in candidates if (job.id, job.content_hash) not in ranked]
    described = [(job, t) for job, t in unranked if _has_description(job)]
    previously_scored = set(
        await session.scalars(select(Ranking.job_id).where(Ranking.resume_id == resume.id).distinct())
    )
    selected = _interleave_by_company(described, previously_scored)[:limit]
    return _RankSelection(
        jobs=[job for job, _ in selected],
        eligible=len(candidates),
        already_ranked=len(candidates) - len(unranked),
        undescribed_ids={job.id for job, _ in unranked} - {job.id for job, _ in described},
        tiers=Counter(t for _, t in selected),
    )


async def _jobs_needing_rank(
    session, resume: Resume, provider: str, model: str, comp_baseline: int, limit: int
) -> list[Job]:
    return (await _select_for_rank(session, resume, provider, model, comp_baseline, limit)).jobs


async def _distill_preferences(progress, session, provider: LLMProvider, resume: Resume) -> Resume:
    """Refresh the learned note when ratings arrived since the last one; a failure keeps the old note."""
    stored = await session.get(Resume, resume.id) or resume
    if not (pending := await preferences.new_rating_count(session, stored)):
        return stored
    try:
        await preferences.refresh_preferences(session, provider, stored)
    except preferences.PreferencesError as e:
        log.warning("learned preferences failed resume_id=%s: %s", stored.id, str(e)[:MAX_RANK_ERROR_CHARS])
        await progress.update(
            f"[{stored.label}] learned preferences not updated: {str(e)[:MAX_RANK_ERROR_CHARS]}"
        )
    else:
        await progress.update(f"[{stored.label}] learned preferences updated from {pending} new ratings")
    return stored


async def _review(
    progress, review_provider: LLMProvider, provider_type, model, resumes: list[Resume], app_settings
) -> None:
    """Second pass over the top rankings; a failure here never fails the sync."""
    for resume in resumes:
        try:
            result = await review.review_rankings(
                db.sessionmaker(),
                review_provider,
                resume,
                app_settings.comp_baseline,
                app_settings.max_review_per_sync,
                provider_type,
                model,
            )
        except Exception:
            log.exception("review failed resume_id=%s", resume.id)
            await progress.update(f"[{resume.label}] review failed; first-pass rankings kept")
            continue
        if result.reviewed:
            await progress.update(f"[{resume.label}] reviewed {result.reviewed} ({result.changed} changed)")
        if result.aborted:
            await progress.update(f"[{resume.label}] review stopped: {result.aborted[:MAX_RANK_ERROR_CHARS]}")
            return


async def _rank(
    progress,
    provider: LLMProvider,
    provider_type,
    model,
    resumes,
    app_settings,
    review_provider: LLMProvider | None = None,
) -> None:
    work: list[tuple[Resume, list[Job]]] = []
    undescribed: set[int] = set()
    async with db.sessionmaker()() as session:
        resumes = [await _distill_preferences(progress, session, provider, r) for r in resumes]
        for resume in resumes:
            selection = await _select_for_rank(
                session,
                resume,
                provider_type,
                model,
                app_settings.comp_baseline,
                app_settings.max_rank_per_sync,
            )
            work.append((resume, selection.jobs))
            tier_counts = " ".join(f"tier{tier}={count}" for tier, count in sorted(selection.tiers.items()))
            undescribed |= selection.undescribed_ids
            await progress.update(
                f'rank selection resume={resume.id} "{resume.label}": {selection.eligible} eligible, '
                f"{selection.already_ranked} already ranked, {len(selection.undescribed_ids)} skipped "
                f"(no description), {len(selection.jobs)} selected ({tier_counts}) "
                f"provider={provider_type} model={model}"
            )
    if undescribed:
        await progress.update(f"Skipped {len(undescribed)} jobs with no description")
    total = sum(len(jobs) for _, jobs in work)
    await progress.update(
        f"Ranking {total} job/resume pairs with {provider_type}:{model}",
        phase="ranking",
        progress_done=0,
        progress_total=total,
    )
    done = 0
    longest = max((len(jobs) for _, jobs in work), default=0)
    # Rounds across resumes so an interrupted sync leaves every resume partly ranked.
    for offset in range(0, longest, RANK_ROUND):
        for resume, jobs in work:
            batch = jobs[offset : offset + RANK_ROUND]
            if not batch:
                continue

            async def on_progress(
                ok: bool, job: Job, error: str | None = None, _label=resume.label, _resume_id=resume.id
            ) -> None:
                nonlocal done
                done += 1
                if not ok:
                    progress.note_rank_failure(_resume_id, job, error)
                await progress.bump_stats(**({"ranked": 1} if ok else {"rank_errors": 1}))
                await progress.update(None if ok else f"[{_label}] {job.title}: {error}", progress_done=done)

            try:
                await ranking.rank_many(
                    db.sessionmaker(), provider, resume, batch, app_settings.comp_baseline, on_progress
                )
            except ranking.RankingAborted as e:
                raise SyncAborted(f"Ranking stopped: {e.reason}") from e
            await progress.update(f"[{resume.label}] ranked {len(batch)} jobs")
    if review_provider is not None:
        await _review(progress, review_provider, provider_type, model, resumes, app_settings)
