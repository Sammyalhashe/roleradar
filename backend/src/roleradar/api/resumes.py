import asyncio
import json
import uuid
from contextlib import contextmanager
from pathlib import Path

import httpx
from fastapi import APIRouter, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, select

from roleradar.ai.tools import BlockedURLError, FetchError, FetchTooLargeError
from roleradar.api.deps import (
    CurrentUser,
    Session,
    load_user_settings,
    owned_resume,
    require_active_provider,
)
from roleradar.config import get_settings
from roleradar.models import Job, JobStatus, JobStatusValue, Ranking, Resume, User
from roleradar.ownership import filter_join, passes_filter
from roleradar.ranking import preferences, profile_hash
from roleradar.resumes import SAMPLE_TYPES, SUPPORTED_TYPES, content_hash, extract_text, remote
from roleradar.schemas import ResumeDefaults, ResumeFromUrl, ResumeOut, ResumeReorder, ResumeUpdate

router = APIRouter(prefix="/api/resumes", tags=["resumes"])
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 64 * 1024
COVER_LETTER_PREVIEW_CHARS = 300


def _parse_tags(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(t).strip() for t in parsed if str(t).strip()]
    except json.JSONDecodeError:
        pass
    return [t.strip() for t in raw.split(",") if t.strip()]


async def _read_upload(file: UploadFile, kind: str = "resume") -> tuple[str, bytes, str]:
    allowed = SAMPLE_TYPES if kind == "cover letter" else SUPPORTED_TYPES
    filename = file.filename or f"{kind.replace(' ', '-')}.txt"
    file_type = Path(filename).suffix.lower().lstrip(".")
    if file_type not in allowed:
        raise HTTPException(415, f"Unsupported {kind} type .{file_type}; use {', '.join(sorted(allowed))}")
    chunks, size = [], 0
    while chunk := await file.read(UPLOAD_CHUNK_BYTES):
        size += len(chunk)
        if size > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"{kind.capitalize()} file too large")
        chunks.append(chunk)
    data = b"".join(chunks)
    try:
        text = await asyncio.to_thread(extract_text, filename, data, allowed)
    except ValueError as e:
        raise HTTPException(422, f"Could not extract text: {e}") from e
    if not text.strip():
        raise HTTPException(422, f"No text could be extracted from the {kind}")
    return filename, data, text


def _store_file(filename: str, data: bytes) -> str:
    resume_dir = get_settings().resume_dir
    resume_dir.mkdir(parents=True, exist_ok=True)
    path = resume_dir / f"{uuid.uuid4().hex}{Path(filename).suffix.lower()}"
    path.write_bytes(data)
    return str(path)


async def to_out(session: Session, resume: Resume) -> ResumeOut:
    current = profile_hash(resume, (await load_user_settings(session, resume.user_id)).comp_baseline)
    fresh_jobs = select(Ranking.job_id).where(Ranking.resume_id == resume.id, Ranking.resume_hash == current)
    dismissed = select(JobStatus.job_id).where(
        JobStatus.resume_id == resume.id, JobStatus.status == JobStatusValue.dismissed
    )
    stale = await session.scalar(
        select(func.count(func.distinct(Ranking.job_id)))
        .join(Job, Job.id == Ranking.job_id)
        .outerjoin(*filter_join(resume.user_id))
        .where(
            Ranking.resume_id == resume.id,
            Ranking.job_id.not_in(fresh_jobs),
            passes_filter(),
            Ranking.job_id.not_in(dismissed),
        )
    )
    out = ResumeOut.model_validate(resume)
    out.text_preview = resume.extracted_text[:600]
    out.stale_ranking_count = stale or 0
    out.feedback_count = await preferences.new_rating_count(session, resume)
    out.has_cover_letter_sample = bool(resume.cover_letter_sample)
    out.cover_letter_sample_preview = (resume.cover_letter_sample or "")[:COVER_LETTER_PREVIEW_CHARS]
    return out


@router.get("/defaults", response_model=ResumeDefaults)
async def defaults(_: CurrentUser) -> ResumeDefaults:
    return ResumeDefaults()


@router.get("", response_model=list[ResumeOut])
async def list_resumes(
    session: Session, user: CurrentUser, include_inactive: bool = False
) -> list[ResumeOut]:
    q = select(Resume).where(Resume.user_id == user.id).order_by(Resume.tab_order, Resume.id)
    if not include_inactive:
        q = q.where(Resume.active)
    return [await to_out(session, r) for r in (await session.execute(q)).scalars()]


@router.post("", response_model=ResumeOut, status_code=201)
async def upload_resume(
    session: Session,
    user: CurrentUser,
    file: UploadFile,
    label: str = Form(...),
    track_tags: str | None = Form(None),
    standing_context: str | None = Form(None),
) -> ResumeOut:
    filename, data, text = await _read_upload(file)
    max_order = await _max_tab_order(session, user)
    resume = Resume(
        user_id=user.id,
        label=label.strip(),
        filename=filename,
        file_type=Path(filename).suffix.lower().lstrip("."),
        file_path=_store_file(filename, data),
        extracted_text=text,
        content_hash=content_hash(text),
        track_tags=_parse_tags(track_tags),
        standing_context=standing_context
        if standing_context is not None
        else get_settings().default_standing_context,
        tab_order=max_order + 1,
    )
    session.add(resume)
    await session.commit()
    return await to_out(session, resume)


async def _max_tab_order(session: Session, user: User) -> int:
    return await session.scalar(select(func.max(Resume.tab_order)).where(Resume.user_id == user.id)) or 0


@router.get("/{resume_id}", response_model=ResumeOut)
async def get_resume(session: Session, user: CurrentUser, resume_id: int) -> ResumeOut:
    return await to_out(session, await owned_resume(session, user, resume_id))


@router.get("/{resume_id}/file")
async def download_resume_file(session: Session, user: CurrentUser, resume_id: int) -> FileResponse:
    resume = await owned_resume(session, user, resume_id)
    if not await asyncio.to_thread(Path(resume.file_path).is_file):
        raise HTTPException(404, "Resume file is missing")
    return FileResponse(resume.file_path, filename=resume.filename)


@router.patch("/{resume_id}", response_model=ResumeOut)
async def update_resume(session: Session, user: CurrentUser, resume_id: int, body: ResumeUpdate) -> ResumeOut:
    resume = await owned_resume(session, user, resume_id)
    changes = body.model_dump(exclude_unset=True)
    if "cover_letter_sample" in changes:
        resume.cover_letter_sample = (changes.pop("cover_letter_sample") or "").strip() or None
        resume.cover_letter_sample_filename = None
    for k, v in changes.items():
        setattr(resume, k, v)
    await session.commit()
    return await to_out(session, resume)


@router.post("/{resume_id}/preferences/refresh", response_model=ResumeOut)
async def refresh_learned_preferences(session: Session, user: CurrentUser, resume_id: int) -> ResumeOut:
    resume = await owned_resume(session, user, resume_id)
    _, provider = await require_active_provider(session, user.id)
    try:
        await preferences.refresh_preferences(session, provider, resume)
    except preferences.PreferencesError as e:
        raise HTTPException(502, f"Could not update learned preferences: {e}") from e
    return await to_out(session, resume)


def _apply_document(resume: Resume, filename: str, data: bytes, text: str) -> Path:
    """Point the resume at a newly stored file; returns the old file path to delete after commit."""
    old_path = Path(resume.file_path)
    resume.filename = filename
    resume.file_type = Path(filename).suffix.lower().lstrip(".")
    resume.file_path = _store_file(filename, data)
    resume.extracted_text = text
    resume.content_hash = content_hash(text)
    return old_path


@router.put("/{resume_id}/file", response_model=ResumeOut)
async def replace_resume_file(
    session: Session, user: CurrentUser, resume_id: int, file: UploadFile
) -> ResumeOut:
    resume = await owned_resume(session, user, resume_id)
    filename, data, text = await _read_upload(file)
    old_path = _apply_document(resume, filename, data, text)
    await session.commit()
    await asyncio.to_thread(old_path.unlink, missing_ok=True)
    return await to_out(session, resume)


@router.put("/{resume_id}/cover-letter-sample", response_model=ResumeOut)
async def upload_cover_letter_sample(
    session: Session, user: CurrentUser, resume_id: int, file: UploadFile
) -> ResumeOut:
    resume = await owned_resume(session, user, resume_id)
    filename, _, text = await _read_upload(file, "cover letter")
    resume.cover_letter_sample, resume.cover_letter_sample_filename = text, filename
    await session.commit()
    return await to_out(session, resume)


@router.delete("/{resume_id}/cover-letter-sample", response_model=ResumeOut)
async def clear_cover_letter_sample(session: Session, user: CurrentUser, resume_id: int) -> ResumeOut:
    resume = await owned_resume(session, user, resume_id)
    resume.cover_letter_sample, resume.cover_letter_sample_filename = None, None
    await session.commit()
    return await to_out(session, resume)


@contextmanager
def _remote_errors():
    try:
        yield
    except BlockedURLError as e:
        raise HTTPException(400, f"URL not allowed: {e}") from e
    except FetchTooLargeError as e:
        raise HTTPException(413, f"Resume too large: {e}") from e
    except FetchError as e:
        raise HTTPException(502, f"Could not fetch resume: {e}") from e
    except TimeoutError as e:
        raise HTTPException(504, "Timed out fetching resume") from e
    except ValueError as e:
        raise HTTPException(422, f"Could not extract text: {e}") from e


async def refresh_from_source(session, client: httpx.AsyncClient, resume: Resume) -> bool:
    """Re-fetch a URL-backed resume; returns True when its content changed (raises on fetch errors)."""
    doc = await remote.fetch_one(client, resume.source_url)
    if content_hash(doc.text) == resume.content_hash:
        return False
    old_path = _apply_document(resume, doc.filename, doc.data, doc.text)
    await session.commit()
    await asyncio.to_thread(old_path.unlink, missing_ok=True)
    return True


@router.post("/from-url", response_model=list[ResumeOut], status_code=201)
async def import_resume_url(session: Session, user: CurrentUser, body: ResumeFromUrl) -> list[ResumeOut]:
    with _remote_errors():
        async with httpx.AsyncClient(timeout=30) as client:
            docs = await remote.discover(client, str(body.url))
    known = set(
        (
            await session.scalars(
                select(Resume.source_url).where(Resume.source_url.is_not(None), Resume.user_id == user.id)
            )
        ).all()
    )
    new_docs = [doc for doc in docs if doc.url not in known]
    if not new_docs:
        raise HTTPException(409, "Every resume at that URL is already imported")
    order = await _max_tab_order(session, user)
    context = (
        body.standing_context
        if body.standing_context is not None
        else get_settings().default_standing_context
    )
    created = []
    for doc in new_docs:
        label = body.label.strip() if len(docs) == 1 else f"{body.label.strip()} · {Path(doc.filename).stem}"
        order += 1
        resume = Resume(
            user_id=user.id,
            label=label[:120],
            filename=doc.filename,
            file_type=Path(doc.filename).suffix.lower().lstrip("."),
            file_path=_store_file(doc.filename, doc.data),
            extracted_text=doc.text,
            content_hash=content_hash(doc.text),
            source_url=doc.url,
            track_tags=[t.strip() for t in body.track_tags if t.strip()],
            standing_context=context,
            tab_order=order,
        )
        session.add(resume)
        created.append(resume)
    await session.commit()
    return [await to_out(session, r) for r in created]


@router.post("/{resume_id}/refresh", response_model=ResumeOut)
async def refresh_resume(session: Session, user: CurrentUser, resume_id: int) -> ResumeOut:
    resume = await owned_resume(session, user, resume_id)
    if not resume.source_url:
        raise HTTPException(400, "This resume was uploaded as a file, not imported from a URL")
    with _remote_errors():
        async with httpx.AsyncClient(timeout=30) as client:
            await refresh_from_source(session, client, resume)
    return await to_out(session, resume)


@router.post("/reorder", response_model=list[ResumeOut])
async def reorder_resumes(session: Session, user: CurrentUser, body: ResumeReorder) -> list[ResumeOut]:
    for order, rid in enumerate(body.resume_ids):
        resume = await owned_resume(session, user, rid)
        resume.tab_order = order
    await session.commit()
    return await list_resumes(session, user)


@router.delete("/{resume_id}", status_code=204)
async def delete_resume(session: Session, user: CurrentUser, resume_id: int) -> None:
    resume = await owned_resume(session, user, resume_id)
    await asyncio.to_thread(Path(resume.file_path).unlink, missing_ok=True)
    await session.delete(resume)
    await session.commit()
