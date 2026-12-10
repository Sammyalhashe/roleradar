from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from roleradar.api.deps import Session
from roleradar.models import SyncRun
from roleradar.schemas import SyncRequest, SyncRunOut
from roleradar.sync import orchestrator

router = APIRouter(prefix="/api/sync", tags=["sync"])


@router.post("", response_model=SyncRunOut, status_code=202)
async def start_sync(body: SyncRequest) -> SyncRunOut:
    try:
        run = await orchestrator.start(body)
    except orchestrator.SyncAlreadyRunning as e:
        raise HTTPException(409, str(e)) from e
    return SyncRunOut.model_validate(run)


@router.get("/latest", response_model=SyncRunOut | None)
async def latest(session: Session) -> SyncRunOut | None:
    run = (await session.execute(select(SyncRun).order_by(SyncRun.id.desc()).limit(1))).scalars().first()
    return SyncRunOut.model_validate(run) if run else None


@router.get("/{run_id}", response_model=SyncRunOut)
async def get_run(session: Session, run_id: int) -> SyncRunOut:
    run = await session.get(SyncRun, run_id)
    if run is None:
        raise HTTPException(404, "Sync run not found")
    return SyncRunOut.model_validate(run)


@router.post("/{run_id}/cancel", response_model=SyncRunOut)
async def cancel(session: Session, run_id: int) -> SyncRunOut:
    orchestrator.cancel(run_id)
    run = await session.get(SyncRun, run_id)
    if run is None:
        raise HTTPException(404, "Sync run not found")
    return SyncRunOut.model_validate(run)
