import asyncio
import logging
from functools import lru_cache
from typing import Any

import httpx
from google.auth.transport.requests import Request
from google.oauth2 import service_account
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar.config import get_settings
from roleradar.models import NativePushToken

log = logging.getLogger(__name__)
FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
FCM_SEND_URL = "https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"
SEND_TIMEOUT_S = 10


@lru_cache
def _load_credentials(path: str) -> service_account.Credentials:
    return service_account.Credentials.from_service_account_file(path, scopes=[FCM_SCOPE])


def _bearer_token(path: str) -> tuple[str, str]:
    """Blocking: returns (access token, project id), refreshing the cached token when expired."""
    credentials = _load_credentials(path)
    if not credentials.valid:
        credentials.refresh(Request())
    return credentials.token, credentials.project_id


def _is_unregistered(response: httpx.Response) -> bool:
    if response.status_code == 404:
        return True
    try:
        details = response.json()["error"].get("details", [])
    except (ValueError, KeyError, AttributeError):
        return False
    return any(isinstance(d, dict) and d.get("errorCode") == "UNREGISTERED" for d in details)


def _message(token: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "message": {
            "token": token,
            "notification": {"title": payload.get("title", ""), "body": payload.get("body", "")},
            "data": {"url": payload.get("url", "/")},
        }
    }


async def send(session: AsyncSession, user_id: int, payload: dict[str, Any]) -> int:
    """FCM to the user's native tokens; no-op without credentials. Returns how many accepted it."""
    credentials_file = get_settings().fcm_credentials_file
    if not credentials_file:
        return 0
    query = select(NativePushToken).where(NativePushToken.user_id == user_id)
    tokens = list((await session.execute(query)).scalars())
    if not tokens:
        return 0
    try:
        access_token, project_id = await asyncio.to_thread(_bearer_token, credentials_file)
    except Exception:
        log.exception("could not get an FCM access token")
        return 0
    url = FCM_SEND_URL.format(project_id=project_id)
    headers = {"Authorization": f"Bearer {access_token}"}
    delivered = 0
    gone: list[int] = []
    async with httpx.AsyncClient(timeout=SEND_TIMEOUT_S) as client:
        for token in tokens:
            try:
                response = await client.post(url, headers=headers, json=_message(token.token, payload))
            except httpx.HTTPError:
                log.exception("fcm push to %s failed", token.token[:12])
                continue
            if response.is_success:
                delivered += 1
            elif _is_unregistered(response):
                gone.append(token.id)
            else:
                log.warning("fcm push to %s failed: %s", token.token[:12], response.status_code)
    if gone:
        await session.execute(delete(NativePushToken).where(NativePushToken.id.in_(gone)))
        await session.commit()
    return delivered
