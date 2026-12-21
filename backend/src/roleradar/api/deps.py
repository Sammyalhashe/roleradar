import re
from dataclasses import replace
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar import secrets_store
from roleradar.ai.providers import LLMProvider, ProviderConfig, build_provider
from roleradar.db import get_session
from roleradar.models import AppSetting, Provider
from roleradar.schemas import ApplicantProfile, AppSettingsOut, ProviderOut

Session = Annotated[AsyncSession, Depends(get_session)]
APP_SETTINGS_KEY = "app"
APPLICANT_PROFILE_KEY = "applicant_profile"


def attachment_response(content: bytes, name: str, media_type: str) -> Response:
    fallback = re.sub(r'["\\\x00-\x1f]|[^\x00-\x7f]', "_", name)
    disposition = f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name)}"
    return Response(content, media_type=media_type, headers={"Content-Disposition": disposition})


async def load_app_settings(session: AsyncSession) -> AppSettingsOut:
    row = await session.get(AppSetting, APP_SETTINGS_KEY)
    return AppSettingsOut.model_validate(row.value) if row else AppSettingsOut()


async def save_app_settings(session: AsyncSession, value: AppSettingsOut) -> None:
    row = await session.get(AppSetting, APP_SETTINGS_KEY)
    if row is None:
        session.add(AppSetting(key=APP_SETTINGS_KEY, value=value.model_dump()))
    else:
        row.value = value.model_dump()
    await session.commit()


async def load_applicant_profile(session: AsyncSession) -> ApplicantProfile:
    row = await session.get(AppSetting, APPLICANT_PROFILE_KEY)
    return ApplicantProfile.model_validate(row.value) if row else ApplicantProfile()


async def save_applicant_profile(session: AsyncSession, value: ApplicantProfile) -> None:
    row = await session.get(AppSetting, APPLICANT_PROFILE_KEY)
    if row is None:
        session.add(AppSetting(key=APPLICANT_PROFILE_KEY, value=value.model_dump()))
    else:
        row.value = value.model_dump()
    await session.commit()


def provider_config(row: Provider) -> ProviderConfig:
    return ProviderConfig(
        type=row.type,
        model=row.model,
        base_url=row.base_url,
        api_key=secrets_store.decrypt(row.api_key_enc),
        web_search=row.web_search,
        timeout_s=row.timeout_s,
        concurrency=row.concurrency,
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


async def active_provider_row(session: AsyncSession) -> Provider | None:
    return (await session.execute(select(Provider).where(Provider.is_active))).scalars().first()


async def require_active_provider(
    session: AsyncSession, task: Task | None = None
) -> tuple[Provider, LLMProvider]:
    row = await active_provider_row(session)
    if row is None:
        raise HTTPException(409, "No active AI provider configured")
    provider = task_provider(row, task) if task else build_provider(provider_config(row))
    return row, provider
