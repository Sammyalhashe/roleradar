"""Background cover letter generation, polled by the UI like interview prep.

Sessions are never held across the AI call: a WAL read snapshot held that long would make the
final write fail with "database is locked".
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from roleradar import db
from roleradar.ai.providers import build_provider
from roleradar.api.deps import active_provider_row, load_app_settings, task_config, task_model
from roleradar.coverletter import resume_fingerprint
from roleradar.coverletter.prompts import SCHEMA, SYSTEM, user_prompt
from roleradar.models import CoverLetter, Job, Ranking, Resume, utcnow
from roleradar.ranking import profile_hash

log = logging.getLogger(__name__)
PENDING_TIMEOUT = timedelta(minutes=15)

_tasks: set[asyncio.Task] = set()
_start_lock = asyncio.Lock()


class NoProviderError(Exception):
    pass


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


async def start(
    job_id: int, resume_id: int, instructions: str | None = None, force: bool = False
) -> CoverLetter:
    """Start (or return the in-flight) generation; a ready letter is only rewritten when forced."""
    async with _start_lock:
        async with db.sessionmaker()() as session:
            job, resume = await session.get(Job, job_id), await session.get(Resume, resume_id)
            if job is None or resume is None:
                raise LookupError("Resume or job not found")
            letter = await session.scalar(
                select(CoverLetter).where(CoverLetter.job_id == job_id, CoverLetter.resume_id == resume_id)
            )
            if letter is not None:
                in_flight = (
                    letter.status == "pending" and utcnow() - _aware(letter.updated_at) < PENDING_TIMEOUT
                )
                if in_flight or (letter.status == "ready" and not force):
                    return letter
            row = await active_provider_row(session, resume.user_id)
            if row is None:
                raise NoProviderError("No active AI provider is configured")
            if letter is None:
                letter = CoverLetter(job_id=job_id, resume_id=resume_id)
                session.add(letter)
            letter.status, letter.error = "pending", None
            letter.instructions = (instructions or "").strip() or None
            letter.provider, letter.model = row.type, task_model(row, "writing")
            letter.updated_at = utcnow()
            await session.commit()
        task = asyncio.create_task(_generate(letter.id))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return letter


async def _generate(letter_id: int) -> None:
    try:
        async with db.sessionmaker()() as session:
            letter = await session.get(CoverLetter, letter_id)
            job, resume = await session.get(Job, letter.job_id), await session.get(Resume, letter.resume_id)
            comp_baseline = (await load_app_settings(session, resume.user_id)).comp_baseline
            row = await active_provider_row(session, resume.user_id)
            ranking = await session.scalar(
                select(Ranking)
                .where(Ranking.resume_id == resume.id, Ranking.job_id == job.id)
                .order_by(
                    (Ranking.resume_hash == profile_hash(resume, comp_baseline)).desc(),
                    Ranking.created_at.desc(),
                )
            )
            prompt = user_prompt(resume, job, ranking, letter.body, letter.instructions)
            job_hash, resume_hash = job.content_hash, resume_fingerprint(resume, comp_baseline)
        if row is None:
            raise NoProviderError("No active AI provider is configured")
        data = await build_provider(task_config(row, "writing")).complete_json(SYSTEM, prompt, SCHEMA)
        body = data.get("letter")
        if not isinstance(body, str) or not body.strip():
            raise ValueError("The model returned an empty letter")
        values = {
            "status": "ready",
            "error": None,
            "body": body.strip(),
            "edited": False,
            "job_hash": job_hash,
            "resume_hash": resume_hash,
        }
    except Exception as e:  # noqa: BLE001 - a background task has no caller to surface errors to
        log.exception("cover letter %s failed", letter_id)
        values = {"status": "failed", "error": str(e) or type(e).__name__}
    async with db.sessionmaker()() as session:
        await session.execute(update(CoverLetter).where(CoverLetter.id == letter_id).values(**values))
        await session.commit()


async def recover_interrupted() -> None:
    async with db.sessionmaker()() as session:
        await session.execute(
            update(CoverLetter)
            .where(CoverLetter.status == "pending")
            .values(status="failed", error="Interrupted by a server restart; regenerate")
        )
        await session.commit()


async def wait_idle() -> None:
    """Await in-flight generations (tests and shutdown)."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)
