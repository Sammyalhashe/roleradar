"""Which shared jobs each user can see, and how their personal prefilter verdicts are read."""

from sqlalchemy import and_, false, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar.models import AGGREGATOR_ATS_TYPES, Company, Job, JobFilter, User, UserCompany


def followed_company_ids(user_id: int):
    return select(UserCompany.company_id).where(UserCompany.user_id == user_id)


def _followed_aggregators(user_id: int):
    return (
        select(Company.ats_type)
        .join(UserCompany, UserCompany.company_id == Company.id)
        .where(UserCompany.user_id == user_id, Company.ats_type.in_(AGGREGATOR_ATS_TYPES))
    )


def visible_jobs(user: User):
    """Jobs from followed boards, jobs discovered for the user, and unattributed board-less jobs (aggregator
    postings) for followers of that aggregator; admins also see unattributed legacy jobs."""
    unattributed = Job.company_id.is_(None) & Job.discovered_for_user_id.is_(None)
    return or_(
        Job.company_id.in_(followed_company_ids(user.id)),
        Job.discovered_for_user_id == user.id,
        unattributed & (true() if user.is_admin else Job.source.in_(_followed_aggregators(user.id))),
    )


async def job_visible_to(session: AsyncSession, user: User, job_id: int) -> Job | None:
    return await session.scalar(select(Job).where(Job.id == job_id, visible_jobs(user)))


async def viewer_ids(session: AsyncSession, job: Job) -> set[int]:
    ids: set[int] = set()
    if job.company_id is not None:
        ids |= set(await session.scalars(followed_by(job.company_id)))
    if job.discovered_for_user_id is not None:
        ids.add(job.discovered_for_user_id)
    elif job.company_id is None:
        ids |= set(await session.scalars(select(User.id).where(User.is_admin)))
        if job.source in AGGREGATOR_ATS_TYPES:
            ids |= set(
                await session.scalars(
                    select(UserCompany.user_id)
                    .join(Company, Company.id == UserCompany.company_id)
                    .where(Company.ats_type == job.source)
                )
            )
    return ids


def followed_by(company_id: int):
    return select(UserCompany.user_id).where(UserCompany.company_id == company_id)


def filter_join(user_id: int):
    return JobFilter, and_(JobFilter.job_id == Job.id, JobFilter.user_id == user_id)


def passes_filter():
    """For a query outer-joined with filter_join; a job not yet evaluated for the user passes."""
    return or_(func.coalesce(JobFilter.passed, true()), func.coalesce(JobFilter.override, false()))
