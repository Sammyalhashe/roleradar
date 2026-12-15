from importlib.metadata import version

from fastapi import APIRouter
from sqlalchemy import func, select

from roleradar.api.deps import (
    Session,
    active_provider_row,
    load_app_settings,
    load_applicant_profile,
    provider_out,
    save_app_settings,
    save_applicant_profile,
)
from roleradar.models import Company, Job, Resume, SyncRun
from roleradar.schemas import ApplicantProfile, AppSettingsOut, AppStatus, Health, SyncRunOut

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/health", response_model=Health)
async def health() -> Health:
    return Health(version=version("roleradar"))


@router.get("/status", response_model=AppStatus)
async def status(session: Session) -> AppStatus:
    active = await active_provider_row(session)
    current = (await session.execute(select(SyncRun).order_by(SyncRun.id.desc()).limit(1))).scalars().first()
    return AppStatus(
        ai_configured=active is not None,
        active_provider=provider_out(active) if active else None,
        resume_count=await session.scalar(select(func.count()).select_from(Resume).where(Resume.active)) or 0,
        job_count=await session.scalar(select(func.count()).select_from(Job)) or 0,
        company_count=await session.scalar(select(func.count()).select_from(Company)) or 0,
        current_sync=SyncRunOut.model_validate(current) if current else None,
    )


@router.get("/settings", response_model=AppSettingsOut)
async def get_app_settings(session: Session) -> AppSettingsOut:
    return await load_app_settings(session)


@router.put("/settings", response_model=AppSettingsOut)
async def put_app_settings(session: Session, body: AppSettingsOut) -> AppSettingsOut:
    await save_app_settings(session, body)
    return body


@router.get("/applicant-profile", response_model=ApplicantProfile)
async def get_applicant_profile(session: Session) -> ApplicantProfile:
    return await load_applicant_profile(session)


@router.put("/applicant-profile", response_model=ApplicantProfile)
async def put_applicant_profile(session: Session, body: ApplicantProfile) -> ApplicantProfile:
    await save_applicant_profile(session, body)
    return body
