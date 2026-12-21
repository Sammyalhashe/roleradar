"""Background lookup of hiring contacts for a job.

Same lifecycle as prep/runner.py: the API starts a task and the UI polls; no session is held across
AI calls because a long WAL read snapshot would make the final write fail with "database is locked".
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select, update

from roleradar import db
from roleradar.ai.providers import build_provider
from roleradar.api.deps import active_provider_row, load_app_settings, provider_config
from roleradar.contacts.generate import build_contacts
from roleradar.models import Job, JobContacts, utcnow

log = logging.getLogger(__name__)
PENDING_TIMEOUT = timedelta(minutes=15)

_tasks: set[asyncio.Task] = set()
_start_lock = asyncio.Lock()


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _reset(found: JobContacts, provider: str | None, model: str | None) -> None:
    found.status, found.error = "pending", None
    found.contacts, found.notes, found.email_pattern = [], [], None
    found.provider, found.model = provider, model
    found.updated_at = utcnow()


async def start(job_id: int, user_id: int, force: bool = False) -> JobContacts:
    """Start (or return the in-flight) lookup with the user's provider; a ready one is redone if forced."""
    async with _start_lock:
        async with db.sessionmaker()() as session:
            if await session.get(Job, job_id) is None:
                raise LookupError("Job not found")
            found = await session.scalar(select(JobContacts).where(JobContacts.job_id == job_id))
            if found is not None:
                in_flight = (
                    found.status == "pending" and utcnow() - _aware(found.updated_at) < PENDING_TIMEOUT
                )
                if in_flight or (found.status == "ready" and not force):
                    return found
            else:
                found = JobContacts(job_id=job_id)
                session.add(found)
            row = await active_provider_row(session, user_id)
            _reset(found, row.type if row else None, row.model if row else None)
            await session.commit()
        task = asyncio.create_task(_generate(found.id, job_id, user_id))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return found


async def _generate(contacts_id: int, job_id: int, user_id: int) -> None:
    try:
        async with db.sessionmaker()() as session:
            job = await session.get(Job, job_id)
            app_settings = await load_app_settings(session, user_id)
            row = await active_provider_row(session, user_id)
        provider = build_provider(provider_config(row)) if row else None
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            result = await build_contacts(job, provider, row, app_settings, client)
        async with db.sessionmaker()() as session:
            found = await session.get(JobContacts, contacts_id)
            if found is None:
                return
            found.contacts, found.email_pattern, found.notes = (
                result.contacts,
                result.email_pattern,
                result.notes,
            )
            found.status = "failed" if result.failed else "ready"
            found.error = result.error if result.failed else None
            await session.commit()
    except Exception as e:  # noqa: BLE001 - a background task has no caller to surface errors to
        log.exception("contact lookup %s failed", contacts_id)
        async with db.sessionmaker()() as session:
            await session.execute(
                update(JobContacts)
                .where(JobContacts.id == contacts_id)
                .values(status="failed", error=str(e) or type(e).__name__)
            )
            await session.commit()


async def recover_interrupted() -> None:
    async with db.sessionmaker()() as session:
        await session.execute(
            update(JobContacts)
            .where(JobContacts.status == "pending")
            .values(status="failed", error="Interrupted by a server restart; search again")
        )
        await session.commit()


async def wait_idle() -> None:
    """Await in-flight lookups (tests and shutdown)."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)
