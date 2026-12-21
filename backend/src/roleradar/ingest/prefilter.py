import re
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar.models import Job, JobFilter, User, WorkMode
from roleradar.ownership import viewer_ids, visible_jobs
from roleradar.schemas import UserSettings

ENGINEERING_TITLE = re.compile(
    r"engineer|developer|\bdev\b|\bsre\b|reliability|infrastructure|\binfra\b|architect|programmer|"
    r"\bquant|devops|\bsystems?\b|compiler|technical staff|\bmts\b|researcher|research scientist|"
    r"software|firmware|kernel|low[- ]latency|\bhacker\b",
    re.I,
)


class Prefilterable(Protocol):
    title: str
    location: str
    work_mode: str


# A region with no city almost always means remote anywhere in that region.
NORTH_AMERICA_WIDE = re.compile(
    r"^\s*(?:united states(?: of america)?|usa?|u\.s\.?|north america|americas|canada)"
    r"(?:\s*[/,&|]\s*(?:united states|usa?|canada))?\s*$",
    re.I,
)


def _outside_target_locations(job: Prefilterable, targets: list[str]) -> bool:
    if not targets or job.work_mode == WorkMode.remote or not job.location:
        return False
    if NORTH_AMERICA_WIDE.match(job.location):
        return False
    location = job.location.lower()
    return not any(target.lower() in location for target in targets)


def apply_prefilter(job: Prefilterable, settings: UserSettings) -> tuple[bool, str | None]:
    if not settings.prefilter_enabled:
        return True, None
    for pattern in settings.prefilter_exclude_title_patterns:
        if re.search(pattern, job.title, re.I):
            return False, f"title matches excluded pattern {pattern}"
    if settings.prefilter_require_engineering and not ENGINEERING_TITLE.search(job.title):
        return False, "title does not look like an engineering role"
    if _outside_target_locations(job, settings.prefilter_target_locations):
        return False, f'location "{job.location}" is outside target locations'
    return True, None


async def _settings_for(session: AsyncSession, user_id: int, cache: dict[int, UserSettings]) -> UserSettings:
    if user_id not in cache:
        user = await session.get(User, user_id)
        cache[user_id] = UserSettings.model_validate((user.settings if user else None) or {})
    return cache[user_id]


async def _record(session: AsyncSession, user_id: int, job_id: int, passed: bool, reason: str | None) -> bool:
    verdict = await session.get(JobFilter, (user_id, job_id))
    if verdict is None:
        session.add(JobFilter(user_id=user_id, job_id=job_id, passed=passed, reason=reason))
        return passed
    verdict.passed, verdict.reason = passed, reason
    return passed or verdict.override


async def evaluate_for_viewers(
    session: AsyncSession, job: Job, cache: dict[int, UserSettings], subject: Prefilterable | None = None
) -> bool:
    """Record each viewer's verdict on the job (judged by subject's fields when given); True when it is in
    at least one viewer's pool, or nobody can see it yet."""
    viewers = await viewer_ids(session, job)
    kept = not viewers
    for user_id in viewers:
        passed, reason = apply_prefilter(subject or job, await _settings_for(session, user_id, cache))
        kept |= await _record(session, user_id, job.id, passed, reason)
    return kept


async def refilter_all(session: AsyncSession) -> dict[int, int]:
    """Re-evaluate every visible job for every user; returns how many each user's prefilter excluded."""
    excluded: dict[int, int] = {}
    for user in (await session.scalars(select(User).order_by(User.id))).all():
        settings = UserSettings.model_validate(user.settings or {})
        verdicts = {
            v.job_id: v
            for v in (await session.scalars(select(JobFilter).where(JobFilter.user_id == user.id)))
        }
        count = 0
        for job in (await session.scalars(select(Job).where(visible_jobs(user)))).all():
            passed, reason = apply_prefilter(job, settings)
            if (verdict := verdicts.get(job.id)) is None:
                session.add(JobFilter(user_id=user.id, job_id=job.id, passed=passed, reason=reason))
            else:
                verdict.passed, verdict.reason = passed, reason
            count += not passed
        excluded[user.id] = count
    await session.commit()
    return excluded
