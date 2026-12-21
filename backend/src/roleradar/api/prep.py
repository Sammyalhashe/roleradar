from fastapi import APIRouter, HTTPException, Response
from sqlalchemy import select

from roleradar.api.deps import CurrentUser, Session, attachment_response, load_user_settings
from roleradar.models import InterviewPrep, InterviewPrepFocus, Job, Resume, User
from roleradar.ownership import job_visible_to
from roleradar.prep import export, runner
from roleradar.prep.leetcode import DATASET_CREDITS
from roleradar.ranking import profile_hash
from roleradar.schemas import PrepOut

router = APIRouter(prefix="/api/resumes/{resume_id}/jobs/{job_id}/prep", tags=["prep"])


async def _require(session: Session, user: User, resume_id: int, job_id: int) -> tuple[Resume, Job]:
    resume, job = await session.get(Resume, resume_id), await job_visible_to(session, user, job_id)
    if resume is None or resume.user_id != user.id or job is None:
        raise HTTPException(404, "Resume or job not found")
    return resume, job


async def _out(session: Session, prep: InterviewPrep, resume: Resume, job: Job) -> PrepOut:
    focus = await session.scalar(
        select(InterviewPrepFocus).where(
            InterviewPrepFocus.prep_id == prep.id, InterviewPrepFocus.resume_id == resume.id
        )
    )
    current = profile_hash(resume, (await load_user_settings(session, resume.user_id)).comp_baseline)
    return PrepOut(
        id=prep.id,
        job_id=prep.job_id,
        status=prep.status,
        error=prep.error,
        provider=prep.provider,
        model=prep.model,
        leetcode=prep.leetcode,
        concepts=prep.concepts,
        questions=prep.questions,
        notes=prep.notes,
        stale=prep.status == "ready" and prep.job_hash != job.content_hash,
        focus=focus.items if focus else None,
        focus_stale=focus is not None and focus.resume_hash != current,
        leetcode_credits=DATASET_CREDITS,
        updated_at=prep.updated_at,
    )


@router.get("", response_model=PrepOut | None)
async def get_prep(session: Session, user: CurrentUser, resume_id: int, job_id: int) -> PrepOut | None:
    resume, job = await _require(session, user, resume_id, job_id)
    prep = await session.scalar(select(InterviewPrep).where(InterviewPrep.job_id == job_id))
    return await _out(session, prep, resume, job) if prep else None


async def _reloaded_out(session: Session, user: User, resume_id: int, job_id: int) -> PrepOut:
    # The runner commits in its own session; end this one's WAL snapshot so the new rows are visible.
    await session.rollback()
    out = await get_prep(session, user, resume_id, job_id)
    assert out is not None
    return out


@router.post("", response_model=PrepOut, status_code=202)
async def start_prep(
    session: Session, user: CurrentUser, resume_id: int, job_id: int, force: bool = False
) -> PrepOut:
    await _require(session, user, resume_id, job_id)
    await runner.start(job_id, resume_id, force=force)
    return await _reloaded_out(session, user, resume_id, job_id)


@router.post("/focus", response_model=PrepOut)
async def build_focus(session: Session, user: CurrentUser, resume_id: int, job_id: int) -> PrepOut:
    await _require(session, user, resume_id, job_id)
    prep_id = await session.scalar(select(InterviewPrep.id).where(InterviewPrep.job_id == job_id))
    if prep_id is None:
        raise HTTPException(409, "Prepare the interview pack first")
    try:
        await runner.build_focus_for(prep_id, resume_id)
    except runner.FocusUnavailableError as e:
        raise HTTPException(409, str(e)) from e
    except Exception as e:  # noqa: BLE001 - provider errors come in many types
        raise HTTPException(502, f"Focus generation failed: {e}") from e
    return await _reloaded_out(session, user, resume_id, job_id)


@router.get("/download")
async def download_prep(session: Session, user: CurrentUser, resume_id: int, job_id: int) -> Response:
    resume, job = await _require(session, user, resume_id, job_id)
    prep = await session.scalar(select(InterviewPrep).where(InterviewPrep.job_id == job_id))
    if prep is None or prep.status != "ready":
        raise HTTPException(404, "No interview prep to download")
    content = export.prep_to_pdf(await _out(session, prep, resume, job), job, resume.label)
    name = f"Interview Prep - {job.company_name} - {job.title}.pdf"
    return attachment_response(content, name, "application/pdf")
