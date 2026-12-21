import re
from dataclasses import replace
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar import auth, secrets_store
from roleradar.ai.providers import LLMProvider, ProviderConfig, build_provider
from roleradar.ai.providers.cli import account_dir_for
from roleradar.config import get_settings
from roleradar.db import get_session
from roleradar.migrate import APP_SETTINGS_KEY
from roleradar.models import OWNER_ID, AppSetting, Provider, Resume, User
from roleradar.schemas import ApplicantProfile, AppSettingsOut, ProviderOut, SystemSettings, UserSettings

Session = Annotated[AsyncSession, Depends(get_session)]


async def current_actor(request: Request, session: Session) -> User | None:
    """The calling user; None for the scheduler. A wrong bearer or a bad Access token is a 401."""
    scheme, _, credential = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer":
        if auth.is_scheduler(credential):
            return None
        raise HTTPException(401, "Invalid bearer token")
    try:
        if not get_settings().access_enabled:
            return await auth.owner(session)
        assertion = request.headers.get(auth.ACCESS_HEADER)
        if not assertion:
            raise auth.AuthError("Missing Cloudflare Access token")
        claims = await auth.access_claims(assertion)
    except auth.AuthError as e:
        raise HTTPException(401, str(e)) from e
    email = claims.get("email")
    if not isinstance(email, str) or "@" not in email:
        raise HTTPException(401, "The Access token has no email")
    name = claims.get("name")
    return await auth.user_for_email(session, email, name if isinstance(name, str) else "")


Actor = Annotated[User | None, Depends(current_actor)]


async def current_user(actor: Actor) -> User:
    if actor is None:
        raise HTTPException(403, "The scheduler token cannot act as a user")
    return actor


CurrentUser = Annotated[User, Depends(current_user)]


async def admin_user(user: CurrentUser) -> User:
    if not user.is_admin:
        raise HTTPException(403, "Admins only")
    return user


AdminUser = Annotated[User, Depends(admin_user)]


async def admin_or_scheduler(actor: Actor) -> User | None:
    if actor is not None and not actor.is_admin:
        raise HTTPException(403, "Admins only")
    return actor


AdminOrScheduler = Annotated[User | None, Depends(admin_or_scheduler)]


async def owned_resume(session: AsyncSession, user: User, resume_id: int) -> Resume:
    resume = await session.get(Resume, resume_id)
    if resume is None or resume.user_id != user.id:
        raise HTTPException(404, "Resume not found")
    return resume


def attachment_response(content: bytes, name: str, media_type: str) -> Response:
    fallback = re.sub(r'["\\\x00-\x1f]|[^\x00-\x7f]', "_", name)
    disposition = f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name)}"
    return Response(content, media_type=media_type, headers={"Content-Disposition": disposition})


async def load_system_settings(session: AsyncSession) -> SystemSettings:
    row = await session.get(AppSetting, APP_SETTINGS_KEY)
    return SystemSettings.model_validate(row.value) if row else SystemSettings()


async def save_system_settings(session: AsyncSession, value: SystemSettings) -> None:
    row = await session.get(AppSetting, APP_SETTINGS_KEY)
    if row is None:
        session.add(AppSetting(key=APP_SETTINGS_KEY, value=value.model_dump()))
    else:
        row.value = value.model_dump()
    await session.commit()


async def _user(session: AsyncSession, user_id: int) -> User:
    user = await session.get(User, user_id)
    if user is None:
        raise LookupError(f"User {user_id} not found")
    return user


async def load_user_settings(session: AsyncSession, user_id: int) -> UserSettings:
    return UserSettings.model_validate((await _user(session, user_id)).settings or {})


async def save_user_settings(session: AsyncSession, user_id: int, value: UserSettings) -> None:
    (await _user(session, user_id)).settings = value.model_dump()
    await session.commit()


async def load_app_settings(session: AsyncSession, user_id: int = OWNER_ID) -> AppSettingsOut:
    system, mine = await load_system_settings(session), await load_user_settings(session, user_id)
    return AppSettingsOut(**system.model_dump(), **mine.model_dump())


async def save_app_settings(session: AsyncSession, value: AppSettingsOut, user_id: int = OWNER_ID) -> None:
    (await _user(session, user_id)).settings = UserSettings.model_validate(value.model_dump()).model_dump()
    await save_system_settings(session, SystemSettings.model_validate(value.model_dump()))


async def load_applicant_profile(session: AsyncSession, user_id: int) -> ApplicantProfile:
    return ApplicantProfile.model_validate((await _user(session, user_id)).applicant_profile or {})


async def save_applicant_profile(session: AsyncSession, user_id: int, value: ApplicantProfile) -> None:
    (await _user(session, user_id)).applicant_profile = value.model_dump()
    await session.commit()


def _owner_is_admin(row: Provider) -> bool:
    """Fail closed: an owner that was not loaded with the row counts as a non-admin."""
    if row.user_id is None:
        return True
    owner = row.__dict__.get("owner")
    return owner is not None and owner.is_admin


def provider_config(row: Provider) -> ProviderConfig:
    return ProviderConfig(
        type=row.type,
        model=row.model,
        base_url=row.base_url,
        api_key=secrets_store.decrypt(row.api_key_enc),
        web_search=row.web_search,
        timeout_s=row.timeout_s,
        concurrency=row.concurrency,
        account_dir=str(account_dir_for(row.id)),
        owner_is_admin=_owner_is_admin(row),
        extra=dict(row.extra or {}),
    )


Task = Literal["rank", "review", "writing"]


def task_model(row: Provider, task: Task) -> str | None:
    """Blank rank/writing models fall back to the main model; a blank review model means no review."""
    chosen = (getattr(row, f"{task}_model") or "").strip()
    if task == "review":
        return chosen or None
    return chosen or row.model


def task_config(row: Provider, task: Task) -> ProviderConfig | None:
    model = task_model(row, task)
    return None if model is None else replace(provider_config(row), model=model)


def task_provider(row: Provider, task: Task) -> LLMProvider | None:
    config = task_config(row, task)
    return None if config is None else build_provider(config)


def provider_out(row: Provider) -> ProviderOut:
    try:
        masked = secrets_store.mask(secrets_store.decrypt(row.api_key_enc))
    except RuntimeError:
        masked = "‹undecryptable›"
    return ProviderOut(
        id=row.id,
        type=row.type,
        name=row.name,
        base_url=row.base_url,
        model=row.model,
        rank_model=row.rank_model,
        review_model=row.review_model,
        writing_model=row.writing_model,
        web_search=row.web_search,
        timeout_s=row.timeout_s,
        concurrency=row.concurrency,
        extra=row.extra or {},
        api_key_masked=masked,
        is_active=row.is_active,
        last_test_ok=row.last_test_ok,
        last_test_message=row.last_test_message,
    )


async def active_provider_row(session: AsyncSession, user_id: int) -> Provider | None:
    query = select(Provider).where(Provider.is_active, Provider.user_id == user_id)
    return (await session.execute(query)).scalars().first()


async def require_active_provider(
    session: AsyncSession, user_id: int, task: Task | None = None
) -> tuple[Provider, LLMProvider]:
    row = await active_provider_row(session, user_id)
    if row is None:
        raise HTTPException(409, "No active AI provider configured")
    provider = task_provider(row, task) if task else build_provider(provider_config(row))
    return row, provider
