"""Per-resume ranking cached by (resume_id, job_id, profile hash, job hash, provider, model)."""

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from roleradar.ai.providers import LLMProvider
from roleradar.ai.providers.common import ProviderFatalError
from roleradar.models import Job, Ranking, Resume, Verdict, utcnow
from roleradar.ranking.prompt import RANKING_SCHEMA, SYSTEM_PROMPT, build_user_prompt, learned_preferences
from roleradar.schemas import RankingResult

log = logging.getLogger(__name__)

MAX_LOGGED_ERROR_CHARS = 300
MAX_CONSECUTIVE_FAILURES = 10

ProgressCallback = Callable[[bool, Job, str | None], Awaitable[None]]


PROMPT_VERSION = "3"

COMP_VIABILITY_FLOOR = 0.3
COMP_CAPPED_SCORE = 65


class RankingError(Exception):
    pass


class RankingAborted(Exception):
    """Raised once by rank_many when every further call is expected to fail."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _fatal_cause(error: BaseException) -> ProviderFatalError | None:
    while error is not None:
        if isinstance(error, ProviderFatalError):
            return error
        error = error.__cause__
    return None


def profile_hash(resume: Resume, comp_baseline: int) -> str:
    """Hash of every resume-side prompt input, so editing context/tags/baseline invalidates rankings."""
    payload = [
        PROMPT_VERSION,
        resume.extracted_text,
        resume.label,
        sorted(resume.track_tags or []),
        resume.standing_context,
        comp_baseline,
    ]
    if learned := learned_preferences(resume):
        payload.append(learned)
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


async def _cached(
    session: AsyncSession, resume: Resume, job: Job, provider: LLMProvider, resume_hash: str
) -> Ranking | None:
    query = select(Ranking).where(
        Ranking.resume_id == resume.id,
        Ranking.job_id == job.id,
        Ranking.resume_hash == resume_hash,
        Ranking.job_hash == job.content_hash,
        Ranking.provider == provider.config.type,
        Ranking.model == provider.config.model,
    )
    return (await session.execute(query)).scalars().first()


async def rank_job(
    session: AsyncSession,
    provider: LLMProvider,
    resume: Resume,
    job: Job,
    comp_baseline: int,
    force: bool = False,
) -> Ranking:
    """Return the cached Ranking (unless force) or call the LLM, validate as schemas.RankingResult
    (with a repair fallback), persist, commit and return it. Raises RankingError on unrecoverable failure."""
    resume_hash = profile_hash(resume, comp_baseline)
    existing = await _cached(session, resume, job, provider, resume_hash)
    if existing is not None and not force:
        return existing
    try:
        raw = await provider.complete_json(
            SYSTEM_PROMPT, build_user_prompt(resume, job, comp_baseline), RANKING_SCHEMA
        )
    except Exception as e:  # noqa: BLE001 - any provider failure is a ranking failure for the caller
        raise RankingError(f"{type(e).__name__}: {e}") from e
    result = coerce_ranking(raw, context=f"job={job.id} resume={resume.id}")

    row = existing or Ranking(
        resume_hash=resume_hash,
        job_hash=job.content_hash,
        provider=provider.config.type,
        model=provider.config.model,
    )
    row.resume_id, row.job_id = resume.id, job.id
    row.fit_score, row.verdict = result.fit_score, result.verdict.value
    row.comp_reality_check, row.comp_viability = result.comp_reality_check, result.comp_viability
    row.why_it_fits_this_resume = result.why_it_fits_this_resume
    row.buzzword_decode = [b.model_dump() for b in result.buzzword_decode]
    row.missing_or_watchouts = list(result.missing_or_watchouts)
    row.raw = raw
    row.reviewed_model, row.first_pass = None, None
    row.created_at = utcnow()
    session.add(row)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        winner = await _cached(session, resume, job, provider, resume_hash)
        if winner is None:
            raise
        return winner
    return row


async def rank_many(
    sessionmaker: async_sessionmaker[AsyncSession],
    provider: LLMProvider,
    resume: Resume,
    jobs: Sequence[Job],
    comp_baseline: int,
    on_progress: ProgressCallback | None = None,
) -> list[Ranking]:
    """Rank jobs with bounded concurrency; per-job failures are reported via on_progress, never raised.

    A fatal provider error (bad key, no credit) or MAX_CONSECUTIVE_FAILURES in a row stops new jobs from
    starting, lets in-flight ones finish, then raises RankingAborted once."""
    limit = asyncio.Semaphore(max(1, provider.config.concurrency))
    abort_reason: str | None = None
    failure_streak = 0

    async def rank_one(job: Job) -> Ranking | None:
        nonlocal abort_reason, failure_streak
        async with limit:
            if abort_reason is not None:
                return None
            try:
                async with sessionmaker() as session:
                    row = await rank_job(session, provider, resume, job, comp_baseline)
            except Exception as e:  # noqa: BLE001 - reported per job so one failure never aborts the batch
                log.warning(
                    "ranking failed resume_id=%s job_id=%s company=%r title=%r provider=%s model=%s: %s: %s",
                    resume.id,
                    job.id,
                    job.company_name,
                    job.title,
                    provider.config.type,
                    provider.config.model,
                    type(e).__name__,
                    str(e)[:MAX_LOGGED_ERROR_CHARS],
                )
                failure_streak += 1
                if abort_reason is None and (fatal := _fatal_cause(e)):
                    abort_reason = str(fatal)
                elif abort_reason is None and failure_streak >= MAX_CONSECUTIVE_FAILURES:
                    abort_reason = (
                        f"{failure_streak} consecutive ranking failures (last: "
                        f"{str(e)[:MAX_LOGGED_ERROR_CHARS]})"
                    )
                if on_progress:
                    await on_progress(False, job, f"{type(e).__name__}: {e}")
                return None
        failure_streak = 0
        if on_progress:
            await on_progress(True, job, None)
        return row

    results = await asyncio.gather(*(rank_one(job) for job in jobs))
    if abort_reason is not None:
        raise RankingAborted(abort_reason)
    return [r for r in results if r is not None]


_VERDICT_BY_LEADING_WORD = {
    "strong": Verdict.strong_target,
    "worth": Verdict.worth_applying,
    "stretch": Verdict.stretch,
    "pivot": Verdict.stretch,
    "skip": Verdict.skip,
}


_CAPPED_VERDICTS = {Verdict.strong_target, Verdict.worth_applying}


def _coerce_verdict(value: Any, score: int) -> Verdict:
    words = re.sub(r"[^a-z ]", " ", str(value or "").lower()).split()
    for verdict in Verdict:
        if words == re.sub(r"[^a-z ]", " ", verdict.value.lower()).split():
            return verdict
    # Only the leading word is trusted: "Not worth applying" or "Skip - not a strong fit" must not invert.
    if words and words[0] in _VERDICT_BY_LEADING_WORD:
        return _VERDICT_BY_LEADING_WORD[words[0]]
    if score >= 80:
        return Verdict.strong_target
    if score >= 60:
        return Verdict.worth_applying
    return Verdict.stretch if score >= 40 else Verdict.skip


def _coerce_score(value: Any) -> int:
    if isinstance(value, str):
        match = re.search(r"-?\d+(?:\.\d+)?", value)
        if not match:
            raise RankingError(f"fit_score is not numeric: {value!r}")
        value = match.group()
    try:
        return max(0, min(100, round(float(value))))
    except (TypeError, ValueError) as e:
        raise RankingError(f"fit_score is not numeric: {value!r}") from e


def _coerce_viability(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if 1 < number <= 100:
        number /= 100
    return max(0.0, min(1.0, number))


def _coerce_buzzwords(value: Any) -> list[dict[str, str]]:
    if isinstance(value, dict):
        value = [{"phrase": k, "meaning": v} for k, v in value.items()]
    decoded = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, dict) and item.get("phrase") and item.get("meaning"):
            decoded.append({"phrase": str(item["phrase"]), "meaning": str(item["meaning"])})
    return decoded


def _coerce_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    return [str(v) for v in value if str(v).strip()] if isinstance(value, list) else []


def coerce_ranking(data: dict[str, Any], context: str = "") -> RankingResult:
    """Normalize near-miss LLM output (score as text/float, verdict variants, percent viability)."""
    score = _coerce_score(data.get("fit_score"))
    verdict = _coerce_verdict(data.get("verdict"), score)
    viability = _coerce_viability(data.get("comp_viability"))
    if viability is not None and viability < COMP_VIABILITY_FLOOR and verdict in _CAPPED_VERDICTS:
        capped_score = min(score, COMP_CAPPED_SCORE)
        log.info(
            "verdict capped %s: %s/%d -> %s/%d (comp_viability=%.2f)",
            context,
            verdict.value,
            score,
            Verdict.stretch.value,
            capped_score,
            viability,
        )
        verdict, score = Verdict.stretch, capped_score
    try:
        return RankingResult(
            fit_score=score,
            verdict=verdict,
            comp_reality_check=str(data.get("comp_reality_check") or ""),
            comp_viability=viability,
            why_it_fits_this_resume=str(data.get("why_it_fits_this_resume") or ""),
            buzzword_decode=_coerce_buzzwords(data.get("buzzword_decode")),
            missing_or_watchouts=_coerce_strings(data.get("missing_or_watchouts")),
        )
    except ValidationError as e:
        raise RankingError(f"ranking failed validation: {e}") from e
