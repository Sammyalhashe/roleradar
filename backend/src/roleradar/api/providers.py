import time

from fastapi import APIRouter, HTTPException
from sqlalchemy import select, update

from roleradar import secrets_store
from roleradar.ai.providers import ProviderConfig, build_provider, provider_type_infos
from roleradar.api.deps import Session, provider_config, provider_out
from roleradar.config import get_settings
from roleradar.models import Provider
from roleradar.schemas import (
    ConnectionTestResult,
    ProviderCreate,
    ProviderOut,
    ProviderTypeInfo,
    ProviderUpdate,
)

router = APIRouter(prefix="/api/providers", tags=["providers"])


def _check_type_available(type_: str) -> None:
    info = next((i for i in provider_type_infos(get_settings()) if i.type == type_), None)
    if info is None or not info.available:
        reason = info.unavailable_reason if info else "unknown provider type"
        raise HTTPException(400, f"Provider type {type_} is not available: {reason}")


async def _get_or_404(session: Session, provider_id: int) -> Provider:
    row = await session.get(Provider, provider_id)
    if row is None:
        raise HTTPException(404, "Provider not found")
    return row


async def _run_test(config: ProviderConfig) -> ConnectionTestResult:
    start = time.perf_counter()
    try:
        result = await build_provider(config).test_connection()
    except Exception as e:  # noqa: BLE001 - surfaced to the user verbatim
        return ConnectionTestResult(ok=False, message=f"{type(e).__name__}: {e}")
    if result.latency_ms is None:
        result.latency_ms = int((time.perf_counter() - start) * 1000)
    return result


@router.get("/types", response_model=list[ProviderTypeInfo])
async def list_types() -> list[ProviderTypeInfo]:
    return provider_type_infos(get_settings())


@router.get("", response_model=list[ProviderOut])
async def list_providers(session: Session) -> list[ProviderOut]:
    rows = (await session.execute(select(Provider).order_by(Provider.id))).scalars()
    return [provider_out(r) for r in rows]


@router.post("", response_model=ProviderOut, status_code=201)
async def create_provider(session: Session, body: ProviderCreate) -> ProviderOut:
    _check_type_available(body.type)
    data = body.model_dump(exclude={"api_key", "activate"})
    row = Provider(**data, api_key_enc=secrets_store.encrypt(body.api_key) if body.api_key else None)
    if body.activate:
        await session.execute(update(Provider).values(is_active=False))
        row.is_active = True
    session.add(row)
    await session.commit()
    return provider_out(row)


@router.patch("/{provider_id}", response_model=ProviderOut)
async def update_provider(session: Session, provider_id: int, body: ProviderUpdate) -> ProviderOut:
    row = await _get_or_404(session, provider_id)
    changes = body.model_dump(exclude_unset=True)
    moving_endpoint = "base_url" in changes and changes["base_url"] != row.base_url
    if moving_endpoint and row.api_key_enc and not changes.get("api_key"):
        raise HTTPException(400, "Changing the base URL requires re-entering the API key")
    if "api_key" in changes:
        key = changes.pop("api_key")
        row.api_key_enc = secrets_store.encrypt(key) if key else None
    for k, v in changes.items():
        setattr(row, k, v)
    row.last_test_ok = None
    await session.commit()
    return provider_out(row)


@router.delete("/{provider_id}", status_code=204)
async def delete_provider(session: Session, provider_id: int) -> None:
    await session.delete(await _get_or_404(session, provider_id))
    await session.commit()


@router.post("/{provider_id}/activate", response_model=ProviderOut)
async def activate_provider(session: Session, provider_id: int) -> ProviderOut:
    row = await _get_or_404(session, provider_id)
    await session.execute(update(Provider).values(is_active=False))
    row.is_active = True
    await session.commit()
    return provider_out(row)


@router.post("/{provider_id}/test", response_model=ConnectionTestResult)
async def test_saved_provider(session: Session, provider_id: int) -> ConnectionTestResult:
    row = await _get_or_404(session, provider_id)
    result = await _run_test(provider_config(row))
    row.last_test_ok, row.last_test_message = result.ok, result.message
    await session.commit()
    return result


@router.post("/test", response_model=ConnectionTestResult)
async def test_unsaved_provider(body: ProviderCreate) -> ConnectionTestResult:
    _check_type_available(body.type)
    return await _run_test(
        ProviderConfig(
            type=body.type,
            model=body.model,
            base_url=body.base_url,
            api_key=body.api_key,
            web_search=body.web_search,
            timeout_s=body.timeout_s,
            concurrency=body.concurrency,
            extra=body.extra,
        )
    )
