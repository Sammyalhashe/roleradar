"""Background apply-kit preparation, polled by the UI like the cover letter.

Sessions are never held across the network or AI calls: a WAL read snapshot held that long would
make the final write fail with "database is locked".
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select, update

from roleradar import db
from roleradar.ai.providers import build_provider
from roleradar.api.deps import (
    active_provider_row,
    load_app_settings,
    load_applicant_profile,
    task_config,
    task_model,
)
from roleradar.applykit import fill, forms, kit_fingerprint
from roleradar.applykit.prompts import SCHEMA, SYSTEM, user_prompt
from roleradar.models import ApplyKit, Company, Job, Ranking, Resume, utcnow
from roleradar.ranking import profile_hash
from roleradar.schemas import ApplyAnswer

log = logging.getLogger(__name__)
PENDING_TIMEOUT = timedelta(minutes=15)

_tasks: set[asyncio.Task] = set()
_start_lock = asyncio.Lock()


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


async def start(job_id: int, resume_id: int, force: bool = False) -> ApplyKit:
    """Start (or return the in-flight) preparation; edited answers survive unless forced."""
    async with _start_lock:
        async with db.sessionmaker()() as session:
            job, resume = await session.get(Job, job_id), await session.get(Resume, resume_id)
            if job is None or resume is None:
                raise LookupError("Resume or job not found")
            kit = await session.scalar(
                select(ApplyKit).where(ApplyKit.job_id == job_id, ApplyKit.resume_id == resume_id)
            )
            if kit is not None and kit.status == "pending":
                if utcnow() - _aware(kit.updated_at) < PENDING_TIMEOUT:
                    return kit
            if kit is None:
                kit = ApplyKit(job_id=job_id, resume_id=resume_id)
                session.add(kit)
            kit.status, kit.error = "pending", None
            kit.updated_at = utcnow()
            await session.commit()
        task = asyncio.create_task(_generate(kit.id, force))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return kit


async def _generate(kit_id: int, force: bool) -> None:
    try:
        async with db.sessionmaker()() as session:
            kit = await session.get(ApplyKit, kit_id)
            job, resume = await session.get(Job, kit.job_id), await session.get(Resume, kit.resume_id)
            company = await session.get(Company, job.company_id) if job.company_id else None
            profile = await load_applicant_profile(session, resume.user_id)
            app_settings = await load_app_settings(session, resume.user_id)
            comp_baseline = app_settings.comp_baseline
            row = await active_provider_row(session, resume.user_id)
            ranking = await session.scalar(
                select(Ranking)
                .where(Ranking.resume_id == resume.id, Ranking.job_id == job.id)
                .order_by(
                    (Ranking.resume_hash == profile_hash(resume, comp_baseline)).desc(),
                    Ranking.created_at.desc(),
                )
            )
            edited = {
                key: ApplyAnswer.model_validate(answer)
                for key, answer in (kit.answers or {}).items()
                if not force and answer.get("edited")
            }
            job_hash, resume_hash = job.content_hash, kit_fingerprint(profile, resume, comp_baseline)
        board = forms.resolve_board(job, company)
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as http:
            questions, apply_url, coverage_note = await forms.fetch_questions(
                http, job, company, app_settings.ashby_form_api
            )
        answers, ai_questions = fill.fill_deterministic(
            [q for q in questions if q.key not in edited], profile
        )
        provider_name = model = None
        if ai_questions and row is None:
            answers |= fill.without_provider(ai_questions)
        elif ai_questions:
            provider_name, model = row.type, task_model(row, "writing")
            prompt = user_prompt(resume, job, ranking, profile, ai_questions)
            reply = await build_provider(task_config(row, "writing")).complete_json(SYSTEM, prompt, SCHEMA)
            answers |= fill.validate_ai_answers(ai_questions, reply)
        answers |= edited
        answers = {q.key: answers[q.key] for q in questions if q.key in answers}
        fill.flag_required_blanks(questions, answers)
        values = {
            "status": "ready",
            "error": None,
            "ats": board[0] if board else None,
            "apply_url": apply_url,
            "coverage_note": coverage_note,
            "questions": [q.model_dump() for q in questions],
            "answers": {key: answer.model_dump() for key, answer in answers.items()},
            "job_hash": job_hash,
            "profile_hash": resume_hash,
            "provider": provider_name,
            "model": model,
        }
    except Exception as e:  # noqa: BLE001 - a background task has no caller to surface errors to
        log.exception("apply kit %s failed", kit_id)
        values = {"status": "failed", "error": str(e) or type(e).__name__}
    async with db.sessionmaker()() as session:
        await session.execute(update(ApplyKit).where(ApplyKit.id == kit_id).values(**values))
        await session.commit()


async def recover_interrupted() -> None:
    async with db.sessionmaker()() as session:
        await session.execute(
            update(ApplyKit)
            .where(ApplyKit.status == "pending")
            .values(status="failed", error="Interrupted by a server restart; prepare again")
        )
        await session.commit()


async def wait_idle() -> None:
    """Await in-flight preparations (tests and shutdown)."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)
