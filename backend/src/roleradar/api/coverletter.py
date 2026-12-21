from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from sqlalchemy import select

from roleradar.api.deps import CurrentUser, Session, attachment_response, load_user_settings
from roleradar.coverletter import export, resume_fingerprint, runner
from roleradar.models import CoverLetter, Job, Resume, User
from roleradar.ownership import job_visible_to
from roleradar.schemas import CoverLetterEdit, CoverLetterOut, CoverLetterRequest

router = APIRouter(prefix="/api/resumes/{resume_id}/jobs/{job_id}/cover-letter", tags=["cover-letter"])

MEDIA_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}


async def _require(session: Session, user: User, resume_id: int, job_id: int) -> tuple[Resume, Job]:
    resume, job = await session.get(Resume, resume_id), await job_visible_to(session, user, job_id)
    if resume is None or resume.user_id != user.id or job is None:
        raise HTTPException(404, "Resume or job not found")
    return resume, job


async def _find(session: Session, resume_id: int, job_id: int) -> CoverLetter | None:
    return await session.scalar(
        select(CoverLetter).where(CoverLetter.job_id == job_id, CoverLetter.resume_id == resume_id)
    )


async def _out(session: Session, letter: CoverLetter, resume: Resume, job: Job) -> CoverLetterOut:
    comp_baseline = (await load_user_settings(session, resume.user_id)).comp_baseline
    stale = letter.status == "ready" and (
        letter.job_hash != job.content_hash or letter.resume_hash != resume_fingerprint(resume, comp_baseline)
    )
    return CoverLetterOut(
        id=letter.id,
        job_id=letter.job_id,
        resume_id=letter.resume_id,
        status=letter.status,
        error=letter.error,
        body=letter.body,
        edited=letter.edited,
        instructions=letter.instructions,
        provider=letter.provider,
        model=letter.model,
        stale=stale,
        updated_at=letter.updated_at,
    )


async def get_letter(session: Session, user: User, resume_id: int, job_id: int) -> CoverLetterOut | None:
    resume, job = await _require(session, user, resume_id, job_id)
    letter = await _find(session, resume_id, job_id)
    return await _out(session, letter, resume, job) if letter else None


async def start_letter(
    session: Session, user: User, resume_id: int, job_id: int, instructions: str | None, force: bool
) -> CoverLetterOut:
    await _require(session, user, resume_id, job_id)
    try:
        await runner.start(job_id, resume_id, instructions, force)
    except runner.NoProviderError as e:
        raise HTTPException(409, str(e)) from e
    # The runner commits in its own session; end this one's WAL snapshot so the new rows are visible.
    await session.rollback()
    out = await get_letter(session, user, resume_id, job_id)
    assert out is not None
    return out


@router.get("", response_model=CoverLetterOut | None)
async def read_letter(
    session: Session, user: CurrentUser, resume_id: int, job_id: int
) -> CoverLetterOut | None:
    return await get_letter(session, user, resume_id, job_id)


@router.post("", response_model=CoverLetterOut, status_code=202)
async def write_letter(
    session: Session, user: CurrentUser, resume_id: int, job_id: int, body: CoverLetterRequest | None = None
) -> CoverLetterOut:
    request = body or CoverLetterRequest()
    return await start_letter(session, user, resume_id, job_id, request.instructions, request.force)


@router.put("", response_model=CoverLetterOut)
async def save_edit(
    session: Session, user: CurrentUser, resume_id: int, job_id: int, body: CoverLetterEdit
) -> CoverLetterOut:
    resume, job = await _require(session, user, resume_id, job_id)
    letter = await _find(session, resume_id, job_id)
    if letter is None:
        raise HTTPException(404, "No cover letter to edit")
    if letter.status == "pending":
        raise HTTPException(409, "The letter is still being written")
    letter.body, letter.edited = body.body, True
    await session.commit()
    return await _out(session, letter, resume, job)


def _attachment_name(job: Job, extension: str) -> str:
    return f"Cover Letter - {job.company_name} - {job.title}.{extension}"


@router.get("/download")
async def download(
    session: Session, user: CurrentUser, resume_id: int, job_id: int, format: Literal["docx", "pdf"] = "docx"
) -> Response:
    _, job = await _require(session, user, resume_id, job_id)
    letter = await _find(session, resume_id, job_id)
    if letter is None or not letter.body:
        raise HTTPException(404, "No cover letter to download")
    name = _attachment_name(job, format)
    content = (
        export.to_docx(letter.body, name.removesuffix(f".{format}"))
        if format == "docx"
        else export.to_pdf(letter.body)
    )
    return attachment_response(content, name, MEDIA_TYPES[format])
