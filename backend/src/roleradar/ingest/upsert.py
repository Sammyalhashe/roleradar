import logging
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar.ingest.normalize import NormalizedJob, normalize
from roleradar.ingest.prefilter import apply_prefilter
from roleradar.models import Company, Job, utcnow
from roleradar.schemas import AppSettingsOut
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


def _owner_clause(job: NormalizedJob, company_id: int | None):
    return (
        Job.company_id == company_id
        if company_id is not None
        else (Job.company_id.is_(None) & (func.lower(Job.company_name) == job.company_name.lower()))
    )


async def _find_by_identity(
    session: AsyncSession, job: NormalizedJob, company_id: int | None, exclude_id: int | None = None
) -> Job | None:
    query = select(Job).where(
        _owner_clause(job, company_id),
        Job.normalized_title == job.normalized_title,
        Job.location == job.location,
    )
    if exclude_id is not None:
        query = query.where(Job.id != exclude_id)
    return await session.scalar(query)


async def _find_existing(
    session: AsyncSession, job: NormalizedJob, company_id: int | None
) -> tuple[Job | None, bool]:
    by_url = await session.scalar(select(Job).where(Job.canonical_url == job.canonical_url))
    if by_url is not None:
        return by_url, True
    return await _find_by_identity(session, job, company_id), False


async def upsert_postings(
    session: AsyncSession, company: Company | None, postings: list[RawPosting], settings: AppSettingsOut
) -> UpsertStats:
    stats = UpsertStats()
    now = utcnow()
    owner = (company.id, company.name) if company else None
    normalized = [normalize(raw) for raw in postings]
    batch_urls = {job.canonical_url for job in normalized}
    for job in normalized:
        posting_stats = UpsertStats()
        # A commit per posting rather than SAVEPOINTs: a savepoint pins a SQLite read snapshot, and in WAL
        # mode upgrading a stale snapshot to a write fails instantly with "database is locked".
        try:
            await _upsert_one(session, owner, job, batch_urls, settings, now, posting_stats)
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
    settings: AppSettingsOut,
    now,
    stats: UpsertStats,
) -> None:
    company_id, company_name = owner or (await _find_company_id(session, job.company_name), job.company_name)
    passed, reason = apply_prefilter(job.title, job.description, settings)
    existing, matched_by_url = await _find_existing(session, job, company_id)

    if existing is None:
        row = Job(
            company_id=company_id,
            company_name=company_name,
            source=job.source,
            canonical_url=job.canonical_url,
            prefilter_passed=passed,
            prefilter_reason=reason,
            first_seen_at=now,
            last_seen_at=now,
            **{name: getattr(job, name) for name in REFRESHED_FIELDS},
        )
        session.add(row)
        await session.flush()
        stats.inserted += 1
        if not passed:
            stats.excluded += 1
        else:
            stats.changed_job_ids.append(row.id)
        return

    if not matched_by_url and existing.canonical_url in batch_urls:
        stats.unchanged += 1
        return

    existing.last_seen_at = now
    existing.prefilter_passed, existing.prefilter_reason = passed, reason
    if not passed and not existing.prefilter_override:
        stats.excluded += 1
    if existing.content_hash == job.content_hash or existing.source != job.source:
        stats.unchanged += 1
        return
    identity_changes = (existing.normalized_title, existing.location) != (job.normalized_title, job.location)
    keep_identity = (
        matched_by_url
        and identity_changes
        and await _find_by_identity(session, job, company_id, exclude_id=existing.id) is not None
    )
    for name in REFRESHED_FIELDS:
        if keep_identity and name in IDENTITY_FIELDS:
            continue
        setattr(existing, name, getattr(job, name))
    existing.canonical_url = job.canonical_url
    stats.updated += 1
    if passed or existing.prefilter_override:
        stats.changed_job_ids.append(existing.id)
