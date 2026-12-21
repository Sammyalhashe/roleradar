from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from roleradar.ai.providers import build_provider
from roleradar.api.deps import CurrentUser, Session, active_provider_row, task_config
from roleradar.contacts import runner
from roleradar.contacts.prompts import MESSAGE_SCHEMA, MESSAGE_SYSTEM, message_prompt
from roleradar.models import Job, JobContacts, Resume, User
from roleradar.ownership import job_visible_to
from roleradar.schemas import ContactMessageIn, ContactMessageOut, JobContactsOut

router = APIRouter(tags=["contacts"])


async def _require_job(session: Session, user: User, job_id: int) -> Job:
    job = await job_visible_to(session, user, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return job


@router.get("/api/jobs/{job_id}/contacts", response_model=JobContactsOut | None)
async def get_contacts(session: Session, user: CurrentUser, job_id: int) -> JobContacts | None:
    await _require_job(session, user, job_id)
    return await session.scalar(select(JobContacts).where(JobContacts.job_id == job_id))


@router.post("/api/jobs/{job_id}/contacts", response_model=JobContactsOut, status_code=202)
async def find_contacts(session: Session, user: CurrentUser, job_id: int, force: bool = False) -> JobContacts:
    await _require_job(session, user, job_id)
    await runner.start(job_id, user.id, force=force)
    # The runner commits in its own session; end this one's WAL snapshot so the new rows are visible.
    await session.rollback()
    found = await get_contacts(session, user, job_id)
    assert found is not None
    return found


@router.post("/api/resumes/{resume_id}/jobs/{job_id}/contacts/message", response_model=ContactMessageOut)
async def draft_message(
    session: Session, user: CurrentUser, resume_id: int, job_id: int, body: ContactMessageIn
) -> ContactMessageOut:
    resume, job = await session.get(Resume, resume_id), await job_visible_to(session, user, job_id)
    if resume is None or resume.user_id != user.id or job is None:
        raise HTTPException(404, "Resume or job not found")
    row = await active_provider_row(session, user.id)
    if row is None:
        raise HTTPException(409, "No active AI provider configured")
    prompt = message_prompt(resume, job, body.name, body.title)
    config = task_config(row, "writing")
    await session.rollback()
    try:
        data = await build_provider(config).complete_json(MESSAGE_SYSTEM, prompt, MESSAGE_SCHEMA)
    except Exception as e:  # noqa: BLE001 - provider errors come in many types
        raise HTTPException(502, f"Message drafting failed: {e}") from e
    subject, text = data.get("subject"), data.get("body")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(502, "The model returned an empty message")
    return ContactMessageOut(subject=subject.strip() if isinstance(subject, str) else "", body=text.strip())
