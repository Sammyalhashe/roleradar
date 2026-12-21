import asyncio
import re
import time

from fastapi import APIRouter, HTTPException
from sqlalchemy import select, update

from roleradar import secrets_store
from roleradar.ai import tools
from roleradar.ai.providers import (
    ProviderConfig,
    ProviderError,
    build_provider,
    cli_login,
    is_admin_only,
    provider_type_infos,
)
from roleradar.ai.providers.cli import NOT_SIGNED_IN, account_dir_for, remove_account_dir
from roleradar.api.deps import CurrentUser, Session, provider_config, provider_out
from roleradar.config import get_settings
from roleradar.models import Provider, ProviderType, User
from roleradar.schemas import (
    ConnectionTestResult,
    ProviderCreate,
    ProviderLoginCode,
    ProviderLoginOut,
    ProviderOut,
    ProviderTypeInfo,
    ProviderUpdate,
)

router = APIRouter(prefix="/api/providers", tags=["providers"])
CLI_SHORT_NAMES = {ProviderType.claude_cli: "claude", ProviderType.codex_cli: "codex"}


def _check_type_available(type_: str, user: User) -> None:
    if is_admin_only(type_, get_settings()) and not user.is_admin:
        raise HTTPException(403, f"Provider type {type_} is available to admins only")
    info = next((i for i in provider_type_infos(get_settings()) if i.type == type_), None)
    if info is None or not info.available:
        reason = info.unavailable_reason if info else "unknown provider type"
        raise HTTPException(400, f"Provider type {type_} is not available: {reason}")


async def _get_or_404(session: Session, user: User, provider_id: int) -> Provider:
    row = await session.get(Provider, provider_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(404, "Provider not found")
    return row


async def _check_base_url(base_url: str | None, user: User) -> None:
    if base_url is None or user.is_admin:
        return
    try:
        await tools.ensure_public_url(base_url, get_settings().fetch_allowed_host_ports)
    except tools.BlockedURLError as e:
        raise HTTPException(400, f"Base URL not allowed: {e}") from e


def _without_body(message: str) -> str:
    status = re.search(r"\bHTTP (\d{3})\b", message)
    return f"Connection failed (HTTP {status.group(1)})" if status else "Connection failed"


async def _run_test(config: ProviderConfig, user: User) -> ConnectionTestResult:
    """Non-admins see only the status, never the upstream body: the endpoint may not be theirs to read."""
    start = time.perf_counter()
    try:
        result = await build_provider(config).test_connection()
    except Exception as e:  # noqa: BLE001 - surfaced to the user verbatim
        message = f"{type(e).__name__}: {e}"
        return ConnectionTestResult(ok=False, message=message if user.is_admin else _without_body(message))
    if not result.ok and not user.is_admin and not (result.message or "").startswith(NOT_SIGNED_IN):
        result.message = _without_body(result.message or "")
    if result.latency_ms is None:
        result.latency_ms = int((time.perf_counter() - start) * 1000)
    return result


@router.get("/types", response_model=list[ProviderTypeInfo])
async def list_types(_: CurrentUser) -> list[ProviderTypeInfo]:
    return provider_type_infos(get_settings())


@router.get("", response_model=list[ProviderOut])
async def list_providers(session: Session, user: CurrentUser) -> list[ProviderOut]:
    rows = (
        await session.execute(select(Provider).where(Provider.user_id == user.id).order_by(Provider.id))
    ).scalars()
    return [provider_out(r) for r in rows]


@router.post("", response_model=ProviderOut, status_code=201)
async def create_provider(session: Session, user: CurrentUser, body: ProviderCreate) -> ProviderOut:
    _check_type_available(body.type, user)
    await _check_base_url(body.base_url, user)
    data = body.model_dump(exclude={"api_key", "activate"})
    row = Provider(
        **data, user_id=user.id, api_key_enc=secrets_store.encrypt(body.api_key) if body.api_key else None
    )
    if body.activate:
        await _deactivate_all(session, user)
        row.is_active = True
    session.add(row)
    await session.commit()
    await asyncio.to_thread(remove_account_dir, account_dir_for(row.id))
    return provider_out(row)


@router.patch("/{provider_id}", response_model=ProviderOut)
async def update_provider(
    session: Session, user: CurrentUser, provider_id: int, body: ProviderUpdate
) -> ProviderOut:
    row = await _get_or_404(session, user, provider_id)
    changes = body.model_dump(exclude_unset=True)
    moving_endpoint = "base_url" in changes and changes["base_url"] != row.base_url
    if moving_endpoint and row.api_key_enc and not changes.get("api_key"):
        raise HTTPException(400, "Changing the base URL requires re-entering the API key")
    if moving_endpoint:
        await _check_base_url(changes["base_url"], user)
    if "api_key" in changes:
        key = changes.pop("api_key")
        row.api_key_enc = secrets_store.encrypt(key) if key else None
    for k, v in changes.items():
        setattr(row, k, v)
    row.last_test_ok = None
    await session.commit()
    return provider_out(row)


@router.delete("/{provider_id}", status_code=204)
async def delete_provider(session: Session, user: CurrentUser, provider_id: int) -> None:
    await session.delete(await _get_or_404(session, user, provider_id))
    await session.commit()
    await cli_login.cancel(provider_id)
    await asyncio.to_thread(remove_account_dir, account_dir_for(provider_id))


async def _deactivate_all(session: Session, user: User) -> None:
    await session.execute(update(Provider).where(Provider.user_id == user.id).values(is_active=False))


@router.post("/{provider_id}/activate", response_model=ProviderOut)
async def activate_provider(session: Session, user: CurrentUser, provider_id: int) -> ProviderOut:
    row = await _get_or_404(session, user, provider_id)
    await _deactivate_all(session, user)
    row.is_active = True
    await session.commit()
    return provider_out(row)


@router.post("/{provider_id}/test", response_model=ConnectionTestResult)
async def test_saved_provider(session: Session, user: CurrentUser, provider_id: int) -> ConnectionTestResult:
    row = await _get_or_404(session, user, provider_id)
    if is_admin_only(row.type, get_settings()) and not user.is_admin:
        raise HTTPException(403, f"Provider type {row.type} is available to admins only")
    await _check_base_url(row.base_url, user)
    result = await _run_test(provider_config(row), user)
    row.last_test_ok, row.last_test_message = result.ok, result.message
    await session.commit()
    return result


async def _cli_row(session: Session, user: User, provider_id: int) -> tuple[Provider, str]:
    row = await _get_or_404(session, user, provider_id)
    short_name = CLI_SHORT_NAMES.get(row.type)
    if short_name is None:
        raise HTTPException(400, f"Provider type {row.type} has no sign-in")
    if is_admin_only(row.type, get_settings()) and not user.is_admin:
        raise HTTPException(403, f"Provider type {row.type} is available to admins only")
    return row, short_name


async def _login_out(provider_id: int, short_name: str) -> ProviderLoginOut:
    login = cli_login.get(provider_id)
    account = str(account_dir_for(provider_id))
    if login is not None and login.status == "pending":
        return ProviderLoginOut(
            status="pending", url=login.url, user_code=login.user_code, needs_code=login.needs_code
        )
    signed_in = await cli_login.is_signed_in(short_name, account)
    if login is None:
        return ProviderLoginOut(status="idle", signed_in=signed_in)
    return ProviderLoginOut(status=login.status, signed_in=signed_in, error=login.error)


@router.post("/{provider_id}/login", response_model=ProviderLoginOut)
async def start_login(session: Session, user: CurrentUser, provider_id: int) -> ProviderLoginOut:
    _, short_name = await _cli_row(session, user, provider_id)
    try:
        login = await cli_login.start(provider_id, short_name, str(account_dir_for(provider_id)), user.id)
    except cli_login.LoginBusyError as e:
        raise HTTPException(409, str(e)) from e
    except ProviderError as e:
        raise HTTPException(502, str(e)) from e
    return ProviderLoginOut(
        status="pending", url=login.url, user_code=login.user_code, needs_code=login.needs_code
    )


@router.get("/{provider_id}/login", response_model=ProviderLoginOut)
async def login_status(session: Session, user: CurrentUser, provider_id: int) -> ProviderLoginOut:
    _, short_name = await _cli_row(session, user, provider_id)
    return await _login_out(provider_id, short_name)


@router.post("/{provider_id}/login/code", response_model=ProviderLoginOut)
async def submit_login_code(
    session: Session, user: CurrentUser, provider_id: int, body: ProviderLoginCode
) -> ProviderLoginOut:
    _, short_name = await _cli_row(session, user, provider_id)
    login = cli_login.get(provider_id)
    if not login or login.status != "pending":
        raise HTTPException(409, "No sign-in is waiting for a code; start it again")
    code = body.code.strip()
    if not login.needs_code or not code or any(c.isspace() for c in code):
        raise HTTPException(
            400, "This sign-in takes no pasted code" if not login.needs_code else "Invalid code"
        )
    await cli_login.submit_code(login, code)
    return await _login_out(provider_id, short_name)


@router.delete("/{provider_id}/login", status_code=204)
async def cancel_login(session: Session, user: CurrentUser, provider_id: int) -> None:
    await _cli_row(session, user, provider_id)
    login = cli_login.get(provider_id)
    if login is not None and login.status == "pending":
        await cli_login.cancel(provider_id)
    else:
        await cli_login.sign_out(provider_id, str(account_dir_for(provider_id)))


@router.post("/test", response_model=ConnectionTestResult)
async def test_unsaved_provider(user: CurrentUser, body: ProviderCreate) -> ConnectionTestResult:
    _check_type_available(body.type, user)
    await _check_base_url(body.base_url, user)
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
        ),
        user,
    )
