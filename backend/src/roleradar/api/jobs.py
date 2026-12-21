import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar import ranking
from roleradar.api.deps import (
    CurrentUser,
    Session,
    active_provider_row,
    load_user_settings,
    owned_resume,
    require_active_provider,
    task_model,
)
from roleradar.models import (
    Job,
    JobFilter,
    JobStatus,
    JobStatusValue,
    Ranking,
    Resume,
    User,
    UserCompany,
    Verdict,
    WorkMode,
    utcnow,
)
from roleradar.ownership import filter_join, job_visible_to, visible_jobs
from roleradar.schemas import (
    JobCompare,
    JobDetail,
    JobFeedback,
    JobFeedbackUpdate,
    JobList,
    JobRow,
    JobSort,
    JobStatusUpdate,
    PrefilterOverride,
    RankingOut,
    ResumeRanking,
)

router = APIRouter(prefix="/api", tags=["jobs"])
NYC_AREA = re.compile(r"new york|\bnyc\b|\bny\b|manhattan|brooklyn|jersey city", re.IGNORECASE)


def _pick_ranking(
    candidates: list[Ranking], job: Job, resume_hash: str, provider: str | None, model: str | None
) -> tuple[Ranking | None, bool]:
    """Prefer a ranking matching the current resume profile and job content (active provider/model first)."""
    if not candidates:
        return None, False
    fresh = [r for r in candidates if r.resume_hash == resume_hash and r.job_hash == job.content_hash]
    pool = fresh or candidates
    preferred = [r for r in pool if r.provider == provider and r.model == model]
    chosen = max(preferred or pool, key=lambda r: r.created_at)
    return chosen, not fresh


async def _rows_for_resume(
    session: AsyncSession, resume: Resume, job_ids: list[int] | None = None
) -> list[tuple[Job, str | None, JobFilter | None, JobStatus | None, Ranking | None, bool]]:
    """The jobs the resume's owner can see, with their category, prefilter verdict, status and ranking."""
    owner = await session.get(User, resume.user_id)
    active = await active_provider_row(session, owner.id)
    provider, model = (active.type, task_model(active, "rank")) if active else (None, None)
    resume_hash = ranking.profile_hash(resume, (await load_user_settings(session, owner.id)).comp_baseline)

    jq = (
        select(Job, UserCompany.category, JobFilter)
        .outerjoin(
            UserCompany, (UserCompany.company_id == Job.company_id) & (UserCompany.user_id == owner.id)
        )
        .outerjoin(*filter_join(owner.id))
        .where(visible_jobs(owner))
    )
    rq = select(Ranking).where(Ranking.resume_id == resume.id)
    sq = select(JobStatus).where(JobStatus.resume_id == resume.id)
    if job_ids is not None:
        jq, rq, sq = (
            jq.where(Job.id.in_(job_ids)),
            rq.where(Ranking.job_id.in_(job_ids)),
            sq.where(JobStatus.job_id.in_(job_ids)),
        )

    rankings: dict[int, list[Ranking]] = {}
    for r in (await session.execute(rq)).scalars():
        rankings.setdefault(r.job_id, []).append(r)
    statuses = {s.job_id: s for s in (await session.execute(sq)).scalars()}

    out = []
    for job, category, verdict in (await session.execute(jq)).all():
        chosen, stale = _pick_ranking(rankings.get(job.id, []), job, resume_hash, provider, model)
        out.append((job, category, verdict, statuses.get(job.id), chosen, stale))
    return out


def _to_row(
    job, category, verdict: JobFilter | None, state: JobStatus | None, rank, stale, detail: bool = False
) -> JobRow:
    cls = JobDetail if detail else JobRow
    row = cls.model_validate(job, from_attributes=True)
    row.prefilter_passed = verdict.passed if verdict else True
    row.prefilter_reason = verdict.reason if verdict else None
    row.prefilter_override = verdict.override if verdict else False
    row.company_category = category
    row.status = JobStatusValue(state.status) if state else JobStatusValue.unreviewed
    row.feedback = state.feedback if state else None
    row.feedback_note = state.feedback_note if state else None
    row.ranking = RankingOut.model_validate(rank) if rank else None
    row.ranking_stale = stale
    return row


def _in_location_scope(row: JobRow, scope: str) -> bool:
    is_remote, in_nyc = row.work_mode == WorkMode.remote, bool(NYC_AREA.search(row.location))
    return {"any": True, "nyc_or_remote": is_remote or in_nyc, "nyc": in_nyc, "remote": is_remote}[scope]


def _passes_prefilter(row: JobRow) -> bool:
    return row.prefilter_passed or row.prefilter_override


def _comp_key(row: JobRow) -> float:
    if row.ranking and row.ranking.comp_viability is not None:
        return row.ranking.comp_viability
    return (row.salary_max or row.salary_min or 0) / 1_000_000


def filter_and_sort(
    rows: list[JobRow],
    *,
    sort: JobSort = "fit",
    status: list[JobStatusValue] = (),
    work_mode: list[WorkMode] = (),
    category: list[str] = (),
    min_score: int | None = None,
    q: str | None = None,
    include_excluded: bool = False,
    location_scope: str = "any",
    ranked_only: bool = False,
    matches_only: bool = False,
) -> list[JobRow]:
    def keep(r: JobRow) -> bool:
        if not include_excluded and not _passes_prefilter(r):
            return False
        if status and r.status not in status:
            return False
        if not status and r.status == JobStatusValue.dismissed:
            return False
        if matches_only and (r.ranking is None or r.ranking.verdict == Verdict.skip):
            return False
        if work_mode and r.work_mode not in work_mode:
            return False
        if not _in_location_scope(r, location_scope):
            return False
        if category and r.company_category not in category:
            return False
        if ranked_only and r.ranking is None:
            return False
        if min_score is not None and (r.ranking is None or r.ranking.fit_score < min_score):
            return False
        if q:
            hay = f"{r.title} {r.company_name} {r.location} {' '.join(r.tech_keywords)}".lower()
            if q.lower() not in hay:
                return False
        return True

    kept = [r for r in rows if keep(r)]
    sort_keys = {
        "fit": lambda r: (r.ranking is not None, r.ranking.fit_score if r.ranking else -1),
        "comp": lambda r: (_comp_key(r), r.ranking.fit_score if r.ranking else -1),
        "posted": lambda r: (r.posted_at or r.first_seen_at).timestamp(),
        "company": lambda r: r.company_name.lower(),
    }
    kept.sort(key=sort_keys[sort], reverse=sort != "company")
    return kept


@router.get("/resumes/{resume_id}/jobs", response_model=JobList)
async def list_jobs_for_resume(
    session: Session,
    user: CurrentUser,
    resume_id: int,
    sort: JobSort = "fit",
    status: list[JobStatusValue] = Query(default=[]),
    work_mode: list[WorkMode] = Query(default=[]),
    category: list[str] = Query(default=[]),
    min_score: int | None = None,
    q: str | None = None,
    include_excluded: bool = False,
    location_scope: Literal["any", "nyc_or_remote", "nyc", "remote"] = "any",
    ranked_only: bool = False,
    matches_only: bool = False,
    limit: int = Query(default=500, le=5000),
    offset: int = 0,
) -> JobList:
    resume = await owned_resume(session, user, resume_id)
    rows = [_to_row(*t) for t in await _rows_for_resume(session, resume)]
    in_pool = [r for r in rows if _passes_prefilter(r) and r.status != JobStatusValue.dismissed]
    rows = filter_and_sort(
        rows,
        sort=sort,
        status=status,
        work_mode=work_mode,
        category=category,
        min_score=min_score,
        q=q,
        include_excluded=include_excluded,
        location_scope=location_scope,
        ranked_only=ranked_only,
        matches_only=matches_only,
    )
    return JobList(
        resume_id=resume_id,
        total=len(rows),
        ranked=sum(r.ranking is not None for r in in_pool),
        pool=len(in_pool),
        items=rows[offset : offset + limit],
    )


async def _detail(session: AsyncSession, resume: Resume, job_id: int) -> JobDetail:
    found = await _rows_for_resume(session, resume, [job_id])
    if not found:
        raise HTTPException(404, "Job not found")
    return _to_row(*found[0], detail=True)


@router.get("/resumes/{resume_id}/jobs/{job_id}", response_model=JobDetail)
async def get_job_for_resume(session: Session, user: CurrentUser, resume_id: int, job_id: int) -> JobDetail:
    return await _detail(session, await owned_resume(session, user, resume_id), job_id)


async def _visible_job_or_404(session: AsyncSession, user: User, job_id: int) -> Job:
    job = await job_visible_to(session, user, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return job


async def set_status(
    session: AsyncSession, resume_id: int, job_id: int, status: JobStatusValue, note: str | None = None
) -> None:
    row = await session.get(JobStatus, (resume_id, job_id))
    if row is None:
        session.add(JobStatus(resume_id=resume_id, job_id=job_id, status=status, note=note))
    else:
        row.status, row.note = status, note
    await session.commit()


@router.put("/resumes/{resume_id}/jobs/{job_id}/status", response_model=JobDetail)
async def set_job_status(
    session: Session, user: CurrentUser, resume_id: int, job_id: int, body: JobStatusUpdate
) -> JobDetail:
    resume = await owned_resume(session, user, resume_id)
    await _visible_job_or_404(session, user, job_id)
    await set_status(session, resume_id, job_id, body.status)
    return await _detail(session, resume, job_id)


async def set_feedback(
    session: AsyncSession, resume_id: int, job_id: int, rating: JobFeedback | None, comment: str | None
) -> None:
    row = await session.get(JobStatus, (resume_id, job_id))
    if row is None:
        row = JobStatus(resume_id=resume_id, job_id=job_id)
        session.add(row)
    cleaned = (comment or "").strip() or None
    row.feedback = rating
    row.feedback_note = cleaned if rating else None
    row.feedback_at = utcnow() if rating else None
    await session.commit()


@router.put("/resumes/{resume_id}/jobs/{job_id}/feedback", response_model=JobDetail)
async def set_job_feedback(
    session: Session, user: CurrentUser, resume_id: int, job_id: int, body: JobFeedbackUpdate
) -> JobDetail:
    resume = await owned_resume(session, user, resume_id)
    await _visible_job_or_404(session, user, job_id)
    await set_feedback(session, resume_id, job_id, body.rating, body.comment)
    return await _detail(session, resume, job_id)


@router.post("/resumes/{resume_id}/jobs/{job_id}/rescore", response_model=JobDetail)
async def rescore_job(session: Session, user: CurrentUser, resume_id: int, job_id: int) -> JobDetail:
    resume = await owned_resume(session, user, resume_id)
    job = await _visible_job_or_404(session, user, job_id)
    _, provider = await require_active_provider(session, user.id, "rank")
    settings = await load_user_settings(session, user.id)
    try:
        await ranking.rank_job(session, provider, resume, job, settings.comp_baseline, force=True)
    except ranking.RankingError as e:
        raise HTTPException(502, f"Ranking failed: {e}") from e
    return await _detail(session, resume, job_id)


@router.get("/jobs/{job_id}/compare", response_model=JobCompare)
async def compare_job(session: Session, user: CurrentUser, job_id: int, a: int, b: int) -> JobCompare:
    ra, rb = await owned_resume(session, user, a), await owned_resume(session, user, b)
    detail_a, detail_b = await _detail(session, ra, job_id), await _detail(session, rb, job_id)
    return JobCompare(
        job=detail_a,
        a=ResumeRanking(resume_id=a, label=ra.label, ranking=detail_a.ranking),
        b=ResumeRanking(resume_id=b, label=rb.label, ranking=detail_b.ranking),
    )


@router.put("/jobs/{job_id}/prefilter-override", status_code=204)
async def override_prefilter(
    session: Session, user: CurrentUser, job_id: int, body: PrefilterOverride
) -> None:
    await _visible_job_or_404(session, user, job_id)
    await set_override(session, user.id, job_id, body.override)


async def set_override(session: AsyncSession, user_id: int, job_id: int, override: bool) -> None:
    verdict = await session.get(JobFilter, (user_id, job_id))
    if verdict is None:
        session.add(JobFilter(user_id=user_id, job_id=job_id, override=override))
    else:
        verdict.override = override
    await session.commit()
