from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from roleradar.api.deps import CurrentUser, Session, load_applicant_profile, load_user_settings
from roleradar.applykit import kit_fingerprint, runner
from roleradar.models import ApplyKit, CoverLetter, Job, Resume, User
from roleradar.ownership import job_visible_to
from roleradar.schemas import (
    ApplyAnswer,
    ApplyKitEdit,
    ApplyKitOut,
    ApplyKitRequest,
    ApplyQuestion,
)

router = APIRouter(prefix="/api/resumes/{resume_id}/jobs/{job_id}/apply-kit", tags=["apply-kit"])


async def _require(session: Session, user: User, resume_id: int, job_id: int) -> tuple[Resume, Job]:
    resume, job = await session.get(Resume, resume_id), await job_visible_to(session, user, job_id)
    if resume is None or resume.user_id != user.id or job is None:
        raise HTTPException(404, "Resume or job not found")
    return resume, job


async def _find(session: Session, resume_id: int, job_id: int) -> ApplyKit | None:
    return await session.scalar(
        select(ApplyKit).where(ApplyKit.job_id == job_id, ApplyKit.resume_id == resume_id)
    )


async def _file_links(
    session: Session, kit: ApplyKit, questions: list[ApplyQuestion]
) -> dict[str, str | None]:
    letter = await session.scalar(
        select(CoverLetter).where(CoverLetter.job_id == kit.job_id, CoverLetter.resume_id == kit.resume_id)
    )
    letter_url = (
        f"/api/resumes/{kit.resume_id}/jobs/{kit.job_id}/cover-letter/download?format=docx"
        if letter and letter.body
        else None
    )
    resume_url = f"/api/resumes/{kit.resume_id}/file"
    return {
        q.key: letter_url if "cover" in q.label.lower() or "cover" in q.key else resume_url
        for q in questions
        if q.kind == "file"
    }


async def _out(session: Session, kit: ApplyKit, resume: Resume, job: Job) -> ApplyKitOut:
    profile = await load_applicant_profile(session, resume.user_id)
    settings = await load_user_settings(session, resume.user_id)
    stale = kit.status == "ready" and (
        kit.job_hash != job.content_hash
        or kit.profile_hash != kit_fingerprint(profile, resume, settings.comp_baseline)
    )
    questions = [ApplyQuestion.model_validate(q) for q in kit.questions or []]
    return ApplyKitOut(
        id=kit.id,
        job_id=kit.job_id,
        resume_id=kit.resume_id,
        status=kit.status,
        error=kit.error,
        ats=kit.ats,
        apply_url=kit.apply_url,
        coverage_note=kit.coverage_note,
        questions=questions,
        answers={key: ApplyAnswer.model_validate(a) for key, a in (kit.answers or {}).items()},
        files=await _file_links(session, kit, questions),
        provider=kit.provider,
        model=kit.model,
        stale=stale,
        updated_at=kit.updated_at,
    )


async def get_kit(session: Session, user: User, resume_id: int, job_id: int) -> ApplyKitOut | None:
    resume, job = await _require(session, user, resume_id, job_id)
    kit = await _find(session, resume_id, job_id)
    return await _out(session, kit, resume, job) if kit else None


@router.get("", response_model=ApplyKitOut | None)
async def read_kit(session: Session, user: CurrentUser, resume_id: int, job_id: int) -> ApplyKitOut | None:
    return await get_kit(session, user, resume_id, job_id)


@router.post("", response_model=ApplyKitOut, status_code=202)
async def prepare_kit(
    session: Session, user: CurrentUser, resume_id: int, job_id: int, body: ApplyKitRequest | None = None
) -> ApplyKitOut:
    await _require(session, user, resume_id, job_id)
    await runner.start(job_id, resume_id, (body or ApplyKitRequest()).force)
    # The runner commits in its own session; end this one's WAL snapshot so the new rows are visible.
    await session.rollback()
    out = await get_kit(session, user, resume_id, job_id)
    assert out is not None
    return out


@router.put("", response_model=ApplyKitOut)
async def save_edits(
    session: Session, user: CurrentUser, resume_id: int, job_id: int, body: ApplyKitEdit
) -> ApplyKitOut:
    resume, job = await _require(session, user, resume_id, job_id)
    kit = await _find(session, resume_id, job_id)
    if kit is None:
        raise HTTPException(404, "No apply kit to edit")
    if kit.status == "pending":
        raise HTTPException(409, "The kit is still being prepared")
    known = {q["key"] for q in kit.questions or []}
    if unknown := sorted(set(body.answers) - known):
        raise HTTPException(422, f"Unknown questions: {', '.join(unknown)}")
    answers = dict(kit.answers or {})
    for key, value in body.answers.items():
        if answers.get(key, {}).get("value") != value:
            answers[key] = ApplyAnswer(value=value, edited=True).model_dump()
    kit.answers = answers
    await session.commit()
    return await _out(session, kit, resume, job)
