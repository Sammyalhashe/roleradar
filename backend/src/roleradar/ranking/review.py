"""Second pass: a heavier model re-checks the promising rankings and corrects them in place."""

import asyncio
import json
import logging
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from roleradar.ai.providers import LLMProvider
from roleradar.models import Job, JobStatus, JobStatusValue, Ranking, Resume, Verdict
from roleradar.ranking import (
    MAX_CONSECUTIVE_FAILURES,
    MAX_LOGGED_ERROR_CHARS,
    _fatal_cause,
    coerce_ranking,
    profile_hash,
)
from roleradar.ranking.prompt import RANKING_SCHEMA, SYSTEM_PROMPT, build_user_prompt

log = logging.getLogger(__name__)

STRETCH_REVIEW_MIN_SCORE = 60
REVIEW_INSTRUCTION = "Review this assessment; correct anything wrong and return the full assessment."


@dataclass
class ReviewResult:
    reviewed: int = 0
    changed: int = 0
    aborted: str | None = None


def _promising(row: Ranking) -> bool:
    return row.verdict in (Verdict.strong_target, Verdict.worth_applying) or (
        row.verdict == Verdict.stretch and row.fit_score >= STRETCH_REVIEW_MIN_SCORE
    )


def _first_pass_prompt(row: Ranking) -> str:
    assessment = {
        "fit_score": row.fit_score,
        "verdict": row.verdict,
        "comp_reality_check": row.comp_reality_check,
        "comp_viability": row.comp_viability,
        "why_it_fits_this_resume": row.why_it_fits_this_resume,
        "buzzword_decode": row.buzzword_decode,
        "missing_or_watchouts": row.missing_or_watchouts,
    }
    return f"\n## First-pass assessment\n{json.dumps(assessment, indent=2)}\n\n{REVIEW_INSTRUCTION}\n"


async def _select_for_review(
    session: AsyncSession,
    resume: Resume,
    comp_baseline: int,
    review_model: str,
    rank_provider: str,
    rank_model: str,
    limit: int,
) -> list[tuple[int, int]]:
    dismissed = select(JobStatus.job_id).where(
        JobStatus.resume_id == resume.id, JobStatus.status == JobStatusValue.dismissed
    )
    rows = (
        await session.execute(
            select(Ranking)
            .join(Job, Job.id == Ranking.job_id)
            .where(
                Ranking.resume_id == resume.id,
                Ranking.resume_hash == profile_hash(resume, comp_baseline),
                Ranking.job_hash == Job.content_hash,
                Ranking.provider == rank_provider,
                Ranking.model == rank_model,
                or_(Ranking.reviewed_model.is_(None), Ranking.reviewed_model != review_model),
                Ranking.job_id.not_in(dismissed),
            )
            .order_by(Ranking.fit_score.desc(), Ranking.id)
        )
    ).scalars()
    return [(r.id, r.job_id) for r in rows if _promising(r)][:limit]


async def _review_one(
    session: AsyncSession, provider: LLMProvider, resume: Resume, ranking_id: int, comp_baseline: int
) -> bool:
    """Rewrite one ranking from the reviewer's answer; True when its score or verdict moved."""
    row = await session.get(Ranking, ranking_id)
    job = await session.get(Job, row.job_id)
    prompt = build_user_prompt(resume, job, comp_baseline) + _first_pass_prompt(row)
    raw = await provider.complete_json(SYSTEM_PROMPT, prompt, RANKING_SCHEMA)
    result = coerce_ranking(raw, context=f"review job={job.id} resume={resume.id}")
    before = {"fit_score": row.fit_score, "verdict": row.verdict}
    row.fit_score, row.verdict = result.fit_score, result.verdict.value
    row.comp_reality_check, row.comp_viability = result.comp_reality_check, result.comp_viability
    row.why_it_fits_this_resume = result.why_it_fits_this_resume
    row.buzzword_decode = [b.model_dump() for b in result.buzzword_decode]
    row.missing_or_watchouts = list(result.missing_or_watchouts)
    row.raw = raw
    row.reviewed_model, row.first_pass = provider.config.model, before
    await session.commit()
    return (result.fit_score, result.verdict.value) != (before["fit_score"], before["verdict"])


async def review_rankings(
    sessionmaker: async_sessionmaker[AsyncSession],
    review_provider: LLMProvider,
    resume: Resume,
    comp_baseline: int,
    limit: int,
    rank_provider: str,
    rank_model: str,
) -> ReviewResult:
    """Never raises: per-job failures keep the first pass; a fatal provider error (or a streak of
    failures) stops new reviews and is reported in ReviewResult.aborted."""
    result = ReviewResult()
    if limit <= 0:
        return result
    async with sessionmaker() as session:
        targets = await _select_for_review(
            session,
            resume,
            comp_baseline,
            review_provider.config.model,
            rank_provider,
            rank_model,
            limit,
        )
    gate = asyncio.Semaphore(max(1, review_provider.config.concurrency))
    failure_streak = 0

    async def review_one(ranking_id: int, job_id: int) -> None:
        nonlocal failure_streak
        async with gate:
            if result.aborted is not None:
                return
            try:
                async with sessionmaker() as session:
                    changed = await _review_one(session, review_provider, resume, ranking_id, comp_baseline)
            except Exception as e:  # noqa: BLE001 - a failed review leaves the first pass in place
                log.warning(
                    "review failed resume_id=%s job_id=%s model=%s: %s: %s",
                    resume.id,
                    job_id,
                    review_provider.config.model,
                    type(e).__name__,
                    str(e)[:MAX_LOGGED_ERROR_CHARS],
                )
                failure_streak += 1
                if result.aborted is None and (fatal := _fatal_cause(e)):
                    result.aborted = str(fatal)
                elif result.aborted is None and failure_streak >= MAX_CONSECUTIVE_FAILURES:
                    result.aborted = f"{failure_streak} consecutive review failures"
                return
            failure_streak = 0
            result.reviewed += 1
            result.changed += changed

    await asyncio.gather(*(review_one(*target) for target in targets))
    return result
