from fastapi import APIRouter, HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar.api.deps import Actor, CurrentUser, Session
from roleradar.models import Resume, SyncRun, User
from roleradar.schemas import SyncRequest, SyncRunOut
from roleradar.sync import orchestrator

router = APIRouter(prefix="/api/sync", tags=["sync"])


def _visible_runs(user: User | None):
    query = select(SyncRun)
    if user is not None and not user.is_admin:
        query = query.where(or_(SyncRun.user_id.is_(None), SyncRun.user_id == user.id))
    return query


async def run_out(session: AsyncSession, run: SyncRun, user: User | None) -> SyncRunOut:
    """Non-admins see the scheduler's lines and their own, and only their own failures."""
    out = SyncRunOut.model_validate(run)
    out.log = orchestrator.visible_log(run.log, user)
    if user is None or user.is_admin:
        return out
    stats = dict(run.stats)
    if "rank_failures" in stats:
        mine = set(await session.scalars(select(Resume.id).where(Resume.user_id == user.id)))
        stats["rank_failures"] = [f for f in stats["rank_failures"] if f.get("resume_id") in mine]
    user_errors = stats.pop("user_errors", None)
    if run.user_id is None:
        # Scheduler runs cover everyone: totals, AI usage and server errors are for admins.
        stats = {k: v for k, v in stats.items() if k == "rank_failures"}
        out.error = (user_errors or {}).get(str(user.id))
        if user_errors is not None and out.error is None:
            out.status = "succeeded"
    out.stats = stats
    return out


@router.post("", response_model=SyncRunOut, status_code=202)
async def start_sync(session: Session, actor: Actor, body: SyncRequest) -> SyncRunOut:
    try:
        run = await orchestrator.start(body, user_id=actor.id if actor else None)
    except orchestrator.SyncAlreadyRunning as e:
        raise HTTPException(409, str(e)) from e
    except orchestrator.InsufficientCredits as e:
        raise HTTPException(402, str(e)) from e
    return await run_out(session, run, actor)


async def latest_run(session: AsyncSession, user: User | None = None) -> SyncRun | None:
    query = _visible_runs(user).order_by(SyncRun.id.desc()).limit(1)
    return (await session.execute(query)).scalars().first()


async def _visible_run_or_404(session: AsyncSession, user: User, run_id: int) -> SyncRun:
    run = (await session.execute(_visible_runs(user).where(SyncRun.id == run_id))).scalars().first()
    if run is None:
        raise HTTPException(404, "Sync run not found")
    return run


@router.get("/latest", response_model=SyncRunOut | None)
async def latest(session: Session, user: CurrentUser) -> SyncRunOut | None:
    run = await latest_run(session, user)
    return await run_out(session, run, user) if run else None


@router.get("/{run_id}", response_model=SyncRunOut)
async def get_run(session: Session, user: CurrentUser, run_id: int) -> SyncRunOut:
    return await run_out(session, await _visible_run_or_404(session, user, run_id), user)


@router.post("/{run_id}/cancel", response_model=SyncRunOut)
async def cancel(session: Session, user: CurrentUser, run_id: int) -> SyncRunOut:
    run = await _visible_run_or_404(session, user, run_id)
    if run.user_id != user.id and not user.is_admin:
        raise HTTPException(403, "Only an admin can cancel a scheduled sync")
    orchestrator.cancel(run_id)
    await session.refresh(run)
    return await run_out(session, run, user)
