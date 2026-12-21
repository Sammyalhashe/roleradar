"""Background generation of interview prep packs.

Generation can outlast a proxied HTTP request (Cloudflare cuts at ~100 s), so the API starts a task
and the UI polls. Sessions are never held across AI calls: a WAL read snapshot held that long would
make the final write fail with "database is locked".
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import delete, select, update

from roleradar import db
from roleradar.ai.providers import build_provider
from roleradar.api.deps import active_provider_row, load_app_settings, provider_config
from roleradar.models import InterviewPrep, InterviewPrepFocus, Job, Ranking, Resume, utcnow
from roleradar.prep.generate import build_focus, build_pack
from roleradar.ranking import profile_hash

log = logging.getLogger(__name__)
PENDING_TIMEOUT = timedelta(minutes=15)

_tasks: set[asyncio.Task] = set()
_start_lock = asyncio.Lock()


class FocusUnavailableError(Exception):
    pass


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _reset(prep: InterviewPrep, job: Job, provider: str | None, model: str | None) -> None:
    prep.status, prep.error = "pending", None
    prep.leetcode, prep.concepts, prep.questions, prep.notes = [], [], [], []
    prep.job_hash, prep.provider, prep.model = job.content_hash, provider, model
    prep.updated_at = utcnow()


async def start(job_id: int, resume_id: int, force: bool = False) -> InterviewPrep:
    """Start (or return the in-flight) generation; a ready pack is only rebuilt when forced."""
    async with _start_lock:
        async with db.sessionmaker()() as session:
            job, resume = await session.get(Job, job_id), await session.get(Resume, resume_id)
            if job is None or resume is None:
                raise LookupError("Resume or job not found")
            prep = await session.scalar(select(InterviewPrep).where(InterviewPrep.job_id == job_id))
            if prep is not None:
                in_flight = prep.status == "pending" and utcnow() - _aware(prep.updated_at) < PENDING_TIMEOUT
                if in_flight or (prep.status == "ready" and not force):
                    return prep
            else:
                prep = InterviewPrep(job_id=job_id)
                session.add(prep)
            row = await active_provider_row(session, resume.user_id)
            _reset(prep, job, row.type if row else None, row.model if row else None)
            await session.flush()
            await session.execute(
                delete(InterviewPrepFocus).where(
                    InterviewPrepFocus.prep_id == prep.id, InterviewPrepFocus.resume_id == resume_id
                )
            )
            await session.commit()
        task = asyncio.create_task(_generate(prep.id, job_id, resume_id))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return prep


async def _generate(prep_id: int, job_id: int, resume_id: int) -> None:
    try:
        async with db.sessionmaker()() as session:
            job, resume = await session.get(Job, job_id), await session.get(Resume, resume_id)
            app_settings = await load_app_settings(session, resume.user_id)
            row = await active_provider_row(session, resume.user_id)
        provider = build_provider(provider_config(row)) if row else None
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            pack = await build_pack(job, provider, row, app_settings, client)
        async with db.sessionmaker()() as session:
            prep = await session.get(InterviewPrep, prep_id)
            if prep is None:
                return
            prep.leetcode, prep.concepts, prep.questions, prep.notes = (
                pack.leetcode,
                pack.concepts,
                pack.questions,
                pack.notes,
            )
            prep.status = "failed" if pack.failed else "ready"
            prep.error = "; ".join(pack.notes) if pack.failed else None
            await session.commit()
        if not pack.failed and pack.concepts:
            try:
                await build_focus_for(prep_id, resume_id)
            except FocusUnavailableError as e:
                log.info("skipping focus for resume %s: %s", resume_id, e)
    except Exception as e:  # noqa: BLE001 - a background task has no caller to surface errors to
        log.exception("interview prep %s failed", prep_id)
        async with db.sessionmaker()() as session:
            await session.execute(
                update(InterviewPrep)
                .where(InterviewPrep.id == prep_id)
                .values(status="failed", error=str(e) or type(e).__name__)
            )
            await session.commit()


async def build_focus_for(prep_id: int, resume_id: int) -> InterviewPrepFocus:
    async with db.sessionmaker()() as session:
        prep = await session.get(InterviewPrep, prep_id)
        resume = await session.get(Resume, resume_id)
        if prep is None or resume is None:
            raise LookupError("Prep pack or resume not found")
        if prep.status != "ready":
            raise FocusUnavailableError("Prepare the interview pack first")
        job = await session.get(Job, prep.job_id)
        row = await active_provider_row(session, resume.user_id)
        if row is None:
            raise FocusUnavailableError("No active AI provider configured")
        resume_hash = profile_hash(resume, (await load_app_settings(session, resume.user_id)).comp_baseline)
        ranking = await session.scalar(
            select(Ranking)
            .where(Ranking.resume_id == resume_id, Ranking.job_id == job.id)
            .order_by((Ranking.resume_hash == resume_hash).desc(), Ranking.created_at.desc())
        )
        if ranking is None:
            raise FocusUnavailableError("Rank this job for this resume first")
        watchouts, concepts = list(ranking.missing_or_watchouts), list(prep.concepts)
    items = await build_focus(build_provider(provider_config(row)), resume, job, watchouts, concepts)
    async with db.sessionmaker()() as session:
        focus = await session.scalar(
            select(InterviewPrepFocus).where(
                InterviewPrepFocus.prep_id == prep_id, InterviewPrepFocus.resume_id == resume_id
            )
        )
        if focus is None:
            focus = InterviewPrepFocus(prep_id=prep_id, resume_id=resume_id)
            session.add(focus)
        focus.resume_hash, focus.items, focus.created_at = resume_hash, items, utcnow()
        await session.commit()
        return focus


async def recover_interrupted() -> None:
    async with db.sessionmaker()() as session:
        await session.execute(
            update(InterviewPrep)
            .where(InterviewPrep.status == "pending")
            .values(status="failed", error="Interrupted by a server restart; regenerate")
        )
        await session.commit()


async def wait_idle() -> None:
    """Await in-flight generations (tests and shutdown)."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)
