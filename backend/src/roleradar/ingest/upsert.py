import logging
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar.ingest.normalize import NormalizedJob, normalize
from roleradar.ingest.prefilter import evaluate_for_viewers
from roleradar.models import Company, Job, utcnow
from roleradar.scrapers.base import RawPosting

REFRESHED_FIELDS = (
    "title", "normalized_title", "location", "work_mode", "salary_text", "salary_min", "salary_max",
    "tech_keywords", "description", "posted_at", "content_hash", "external_id",
)  # fmt: skip


IDENTITY_FIELDS = ("title", "normalized_title", "location")

logger = logging.getLogger(__name__)


@dataclass
class UpsertStats:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    excluded: int = 0
    errors: int = 0
    changed_job_ids: list[int] = field(default_factory=list)


async def _find_company_id(session: AsyncSession, name: str) -> int | None:
    return await session.scalar(select(Company.id).where(func.lower(Company.name) == name.lower()))


def _owner_clause(job: NormalizedJob, company_id: int | None, discovered_for: int | None):
    if company_id is not None:
        return Job.company_id == company_id
    clause = Job.company_id.is_(None) & (func.lower(Job.company_name) == job.company_name.lower())
    return clause if discovered_for is None else clause & (Job.discovered_for_user_id == discovered_for)


async def _find_by_identity(
    session: AsyncSession,
    job: NormalizedJob,
    company_id: int | None,
    discovered_for: int | None,
    exclude_id: int | None = None,
) -> Job | None:
    query = select(Job).where(
        _owner_clause(job, company_id, discovered_for),
        Job.normalized_title == job.normalized_title,
        Job.location == job.location,
    )
    if exclude_id is not None:
        query = query.where(Job.id != exclude_id)
    return await session.scalar(query)


async def _find_existing(
    session: AsyncSession, job: NormalizedJob, company_id: int | None, discovered_for: int | None
) -> tuple[Job | None, bool]:
    by_url = await session.scalar(select(Job).where(Job.canonical_url == job.canonical_url))
    if by_url is not None:
        return by_url, True
    return await _find_by_identity(session, job, company_id, discovered_for), False


async def upsert_postings(
    session: AsyncSession,
    company: Company | None,
    postings: list[RawPosting],
    *,
    discovered_for: int | None = None,
) -> UpsertStats:
    """Store postings; each one is prefiltered for every user who can see it (see ownership.viewer_ids)."""
    stats = UpsertStats()
    settings_cache: dict = {}
    now = utcnow()
    owner = (company.id, company.name) if company else None
    normalized = [normalize(raw) for raw in postings]
    batch_urls = {job.canonical_url for job in normalized}
    for job in normalized:
        posting_stats = UpsertStats()
        # A commit per posting rather than SAVEPOINTs: a savepoint pins a SQLite read snapshot, and in WAL
        # mode upgrading a stale snapshot to a write fails instantly with "database is locked".
        try:
            await _upsert_one(
                session, owner, job, batch_urls, discovered_for, settings_cache, now, posting_stats
            )
            await session.commit()
        except Exception:  # noqa: BLE001 - one bad posting must not sink the company batch
            await session.rollback()
            logger.exception("upsert failed for %s", job.canonical_url)
            stats.errors += 1
            continue
        stats.inserted += posting_stats.inserted
        stats.updated += posting_stats.updated
        stats.unchanged += posting_stats.unchanged
        stats.excluded += posting_stats.excluded
        stats.changed_job_ids.extend(posting_stats.changed_job_ids)
    await session.commit()
    return stats


async def _upsert_one(
    session: AsyncSession,
    owner: tuple[int, str] | None,
    job: NormalizedJob,
    batch_urls: set[str],
    discovered_for: int | None,
    settings_cache: dict,
    now,
    stats: UpsertStats,
) -> None:
    if discovered_for is not None:
        # A discovery stays private: linking it to a shared board would show it to that board's followers.
        company_id, company_name = None, job.company_name
    else:
        company_id, company_name = owner or (
            await _find_company_id(session, job.company_name),
            job.company_name,
        )
    existing, matched_by_url = await _find_existing(session, job, company_id, discovered_for)
    if (
        existing is not None
        and discovered_for is not None
        and existing.discovered_for_user_id != discovered_for
    ):
        stats.unchanged += 1
        return

    if existing is None:
        row = Job(
            company_id=company_id,
            company_name=company_name,
            source=job.source,
            canonical_url=job.canonical_url,
            discovered_for_user_id=discovered_for,
            first_seen_at=now,
            last_seen_at=now,
            **{name: getattr(job, name) for name in REFRESHED_FIELDS},
        )
        session.add(row)
        await session.flush()
        stats.inserted += 1
        if not await evaluate_for_viewers(session, row, settings_cache):
            stats.excluded += 1
        else:
            stats.changed_job_ids.append(row.id)
        return

    if not matched_by_url and existing.canonical_url in batch_urls:
        stats.unchanged += 1
        return

    existing.last_seen_at = now
    passed = await evaluate_for_viewers(session, existing, settings_cache, job)
    if not passed:
        stats.excluded += 1
    if existing.content_hash == job.content_hash or existing.source != job.source:
        stats.unchanged += 1
        return
    identity_changes = (existing.normalized_title, existing.location) != (job.normalized_title, job.location)
    keep_identity = (
        matched_by_url
        and identity_changes
        and await _find_by_identity(session, job, company_id, discovered_for, exclude_id=existing.id)
        is not None
    )
    for name in REFRESHED_FIELDS:
        if keep_identity and name in IDENTITY_FIELDS:
            continue
        setattr(existing, name, getattr(job, name))
    existing.canonical_url = job.canonical_url
    stats.updated += 1
    if passed:
        stats.changed_job_ids.append(existing.id)
