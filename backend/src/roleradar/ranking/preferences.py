"""Distill the user's job ratings into a short per-resume note that is fed into every ranking prompt."""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar.ai.providers import LLMProvider
from roleradar.models import Job, JobStatus, Ranking, Resume, utcnow
from roleradar.ranking.prompt import _salary, learned_preferences

log = logging.getLogger(__name__)

MAX_PREFERENCES_CHARS = 1200
MAX_RATED_JOBS = 40
MAX_BULLETS = 8

PREFERENCES_SYSTEM_PROMPT = f"""\
You maintain a short note of one job seeker's durable job preferences, learned from their \
thumbs-up/thumbs-down ratings and comments on jobs.

Rules:
- Return at most {MAX_BULLETS} short bullets, one per line starting with "- ". Cover role type, domain, \
company stage, team, stack and work style.
- Keep statements the user wrote in the current note unless their feedback contradicts them.
- Where the AI verdict disagrees with the user's rating, trust the user.
- Never restate the resume and never invent a preference the feedback does not support.
- Leave out pay and location rules; standing context and the compensation baseline already cover them.
"""

PREFERENCES_SCHEMA = {
    "type": "object",
    "properties": {"preferences": {"type": "string", "description": "bulleted list, one per line"}},
    "required": ["preferences"],
}


class PreferencesError(Exception):
    pass


@dataclass
class RatedJob:
    title: str
    company: str
    location: str
    work_mode: str
    salary: str
    rating: str
    comment: str | None
    ai_verdict: str | None
    ai_score: int | None


def _unprocessed_ratings(resume: Resume):
    pending = [
        JobStatus.resume_id == resume.id,
        JobStatus.feedback.is_not(None),
    ]
    if resume.preferences_updated_at is not None:
        pending.append(JobStatus.feedback_at > resume.preferences_updated_at)
    return pending


async def new_rating_count(session: AsyncSession, resume: Resume) -> int:
    count = await session.scalar(
        select(func.count()).select_from(JobStatus).where(*_unprocessed_ratings(resume))
    )
    return count or 0


async def rated_jobs(session: AsyncSession, resume: Resume) -> list[RatedJob]:
    """The most recent ratings, with the AI's latest verdict on each job for this resume."""
    rows = (
        await session.execute(
            select(JobStatus, Job)
            .join(Job, Job.id == JobStatus.job_id)
            .where(JobStatus.resume_id == resume.id, JobStatus.feedback.is_not(None))
            .order_by(JobStatus.feedback_at.desc())
            .limit(MAX_RATED_JOBS)
        )
    ).all()
    verdicts: dict[int, Ranking] = {}
    rankings = await session.scalars(
        select(Ranking)
        .where(Ranking.resume_id == resume.id, Ranking.job_id.in_([job.id for _, job in rows]))
        .order_by(Ranking.created_at)
    )
    for ranking in rankings:
        verdicts[ranking.job_id] = ranking
    return [
        RatedJob(
            title=job.title,
            company=job.company_name,
            location=job.location or "not listed",
            work_mode=str(job.work_mode),
            salary=_salary(job),
            rating=status.feedback,
            comment=status.feedback_note,
            ai_verdict=verdicts[job.id].verdict if job.id in verdicts else None,
            ai_score=verdicts[job.id].fit_score if job.id in verdicts else None,
        )
        for status, job in rows
    ]


def _describe(rated: RatedJob) -> str:
    ai = f"{rated.ai_verdict} (score {rated.ai_score})" if rated.ai_verdict else "not scored"
    lines = [
        f"- {rated.title} at {rated.company} [{rated.location}; {rated.work_mode}; salary {rated.salary}]",
        f"  User rating: {rated.rating}",
        f"  AI verdict: {ai}",
    ]
    if rated.comment:
        lines.append(f"  User comment: {rated.comment}")
    return "\n".join(lines)


def _build_prompt(resume: Resume, ratings: list[RatedJob]) -> str:
    current = learned_preferences(resume) or "(empty)"
    return (
        f"## Current note\n{current}\n\n"
        f"## Rated jobs (newest first)\n{chr(10).join(_describe(r) for r in ratings)}\n"
    )


def _coerce_note(value: Any) -> str:
    if isinstance(value, list):
        value = "\n".join(f"- {str(item).strip().removeprefix('- ')}" for item in value if str(item).strip())
    if not isinstance(value, str) or not value.strip():
        raise PreferencesError("the model returned no preferences")
    return value.strip()[:MAX_PREFERENCES_CHARS].rstrip()


async def distill_preferences(provider: LLMProvider, resume: Resume, ratings: list[RatedJob]) -> str:
    """One LLM call; raises PreferencesError so callers keep the existing note on any failure."""
    try:
        raw = await provider.complete_json(
            PREFERENCES_SYSTEM_PROMPT, _build_prompt(resume, ratings), PREFERENCES_SCHEMA
        )
    except Exception as e:  # noqa: BLE001 - any provider failure leaves the old note in place
        raise PreferencesError(f"{type(e).__name__}: {e}") from e
    return _coerce_note(raw.get("preferences"))


async def refresh_preferences(session: AsyncSession, provider: LLMProvider, resume: Resume) -> bool:
    """Distill and store the note; returns False (no LLM call) when nothing has been rated yet."""
    ratings = await rated_jobs(session, resume)
    if not ratings:
        return False
    started_at: datetime = utcnow()
    note = await distill_preferences(provider, resume, ratings)
    resume.learned_preferences, resume.preferences_updated_at = note, started_at
    await session.commit()
    log.info(
        "learned preferences updated resume_id=%s ratings=%d chars=%d", resume.id, len(ratings), len(note)
    )
    return True
