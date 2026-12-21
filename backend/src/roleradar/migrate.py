"""One-time move from the single-user schema: everything that existed belongs to the owner."""

from datetime import datetime

from sqlalchemy import exists, insert, literal, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar.auth import PLACEHOLDER_OWNER_EMAIL
from roleradar.config import get_settings
from roleradar.models import (
    OWNER_ID,
    AppSetting,
    Company,
    Job,
    JobFilter,
    JobStatus,
    NativePushToken,
    Provider,
    PushSubscription,
    Resume,
    User,
    UserCompany,
    utcnow,
)
from roleradar.schemas import SystemSettings, UserSettings

MIGRATED_KEY = "multiuser_migrated"
APP_SETTINGS_KEY = "app"
APPLICANT_PROFILE_KEY = "applicant_profile"
DISCOVERY_LAST_RUN_KEY = "discovery_last_run"


async def migrate_to_multiuser(session: AsyncSession) -> None:
    if await session.get(AppSetting, MIGRATED_KEY) is not None:
        return
    owner = await session.get(User, OWNER_ID)
    if owner is None:
        email = next(iter(get_settings().admin_email_list), PLACEHOLDER_OWNER_EMAIL)
        owner = User(id=OWNER_ID, email=email, name="Owner", is_admin=True, settings={}, applicant_profile={})
        session.add(owner)
        await session.flush()

    for model in (Resume, Provider, PushSubscription, NativePushToken):
        # Raw SQL so Resume.updated_at's onupdate neither fires nor needs the column to exist.
        table = model.__tablename__
        await session.execute(
            text(f'UPDATE "{table}" SET user_id = :owner WHERE user_id IS NULL'), {"owner": OWNER_ID}
        )

    unsubscribed = ~exists().where(UserCompany.company_id == Company.id, UserCompany.user_id == OWNER_ID)
    await session.execute(
        insert(UserCompany).from_select(
            ["user_id", "company_id", "category", "priority", "enabled"],
            select(literal(OWNER_ID), Company.id, Company.category, Company.priority, Company.enabled).where(
                unsubscribed
            ),
        )
    )

    unfiltered = ~exists().where(JobFilter.job_id == Job.id, JobFilter.user_id == OWNER_ID)
    await session.execute(
        insert(JobFilter).from_select(
            ["user_id", "job_id", "passed", "reason", "override"],
            select(
                literal(OWNER_ID), Job.id, Job.prefilter_passed, Job.prefilter_reason, Job.prefilter_override
            ).where(unfiltered),
        )
    )

    notified = (
        await session.execute(select(Job.id, Job.notified_at).where(Job.notified_at.is_not(None)))
    ).all()
    owner_resumes = list(await session.scalars(select(Resume.id).where(Resume.user_id == OWNER_ID)))
    for job_id, notified_at in notified:
        for resume_id in owner_resumes:
            status = await session.get(JobStatus, (resume_id, job_id))
            if status is None:
                session.add(JobStatus(resume_id=resume_id, job_id=job_id, notified_at=notified_at))
            elif status.notified_at is None:
                status.notified_at = notified_at

    app = await session.get(AppSetting, APP_SETTINGS_KEY)
    if app is not None:
        owner.settings = UserSettings.model_validate(app.value).model_dump()
        app.value = SystemSettings.model_validate(app.value).model_dump()
    if (profile := await session.get(AppSetting, APPLICANT_PROFILE_KEY)) is not None:
        owner.applicant_profile = dict(profile.value)
    if (last := await session.get(AppSetting, DISCOVERY_LAST_RUN_KEY)) is not None:
        try:
            owner.last_discovery_at = datetime.fromisoformat(last.value["at"])
        except (KeyError, TypeError, ValueError):
            pass

    session.add(AppSetting(key=MIGRATED_KEY, value={"at": utcnow().isoformat()}))
    await session.commit()
