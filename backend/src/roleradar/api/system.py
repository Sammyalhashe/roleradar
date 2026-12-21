from importlib.metadata import version

from fastapi import APIRouter
from sqlalchemy import func, select

from roleradar.api.deps import (
    AdminOrScheduler,
    AdminUser,
    CurrentUser,
    Session,
    active_provider_row,
    load_applicant_profile,
    load_system_settings,
    load_user_settings,
    provider_out,
    save_applicant_profile,
    save_system_settings,
    save_user_settings,
)
from roleradar.api.sync import latest_run, run_out
from roleradar.models import Job, Resume, UserCompany
from roleradar.ownership import visible_jobs
from roleradar.schemas import ApplicantProfile, AppStatus, Health, MeOut, SystemSettings, UserSettings

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/health", response_model=Health)
async def health() -> Health:
    return Health(version=version("roleradar"))


@router.get("/me", response_model=MeOut)
async def me(user: CurrentUser) -> MeOut:
    return MeOut(email=user.email, name=user.name, is_admin=user.is_admin)


@router.get("/status", response_model=AppStatus)
async def status(session: Session, user: CurrentUser) -> AppStatus:
    active = await active_provider_row(session, user.id)
    current = await latest_run(session, user)
    resumes = select(func.count()).select_from(Resume).where(Resume.active, Resume.user_id == user.id)
    companies = select(func.count()).select_from(UserCompany).where(UserCompany.user_id == user.id)
    return AppStatus(
        ai_configured=active is not None,
        active_provider=provider_out(active) if active else None,
        resume_count=await session.scalar(resumes) or 0,
        job_count=await session.scalar(select(func.count()).select_from(Job).where(visible_jobs(user))) or 0,
        company_count=await session.scalar(companies) or 0,
        current_sync=await run_out(session, current, user) if current else None,
    )


@router.get("/settings", response_model=UserSettings)
async def get_user_settings(session: Session, user: CurrentUser) -> UserSettings:
    return await load_user_settings(session, user.id)


@router.put("/settings", response_model=UserSettings)
async def put_user_settings(session: Session, user: CurrentUser, body: UserSettings) -> UserSettings:
    await save_user_settings(session, user.id, body)
    return body


@router.get("/admin/settings", response_model=SystemSettings)
async def get_system_settings(session: Session, _: AdminOrScheduler) -> SystemSettings:
    return await load_system_settings(session)


@router.put("/admin/settings", response_model=SystemSettings)
async def put_system_settings(session: Session, _: AdminUser, body: SystemSettings) -> SystemSettings:
    await save_system_settings(session, body)
    return body


@router.get("/applicant-profile", response_model=ApplicantProfile)
async def get_applicant_profile(session: Session, user: CurrentUser) -> ApplicantProfile:
    return await load_applicant_profile(session, user.id)


@router.put("/applicant-profile", response_model=ApplicantProfile)
async def put_applicant_profile(
    session: Session, user: CurrentUser, body: ApplicantProfile
) -> ApplicantProfile:
    await save_applicant_profile(session, user.id, body)
    return body
