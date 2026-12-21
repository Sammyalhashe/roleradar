"""Who is calling: a Cloudflare Access user, the local scheduler, or (without Access) the owner."""

import asyncio
import hashlib
import hmac
from functools import lru_cache
from typing import Any

import jwt
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar.config import get_settings
from roleradar.models import OWNER_ID, User

ACCESS_HEADER = "Cf-Access-Jwt-Assertion"
SCHEDULER_SUBJECT = b"scheduler"
PLACEHOLDER_OWNER_EMAIL = "owner@localhost"


class AuthError(Exception):
    pass


def scheduler_token() -> str | None:
    secret = get_settings().secret_key
    if not secret:
        return None
    return hmac.new(secret.encode(), SCHEDULER_SUBJECT, hashlib.sha256).hexdigest()


def is_scheduler(credential: str) -> bool:
    expected = scheduler_token()
    return expected is not None and hmac.compare_digest(credential.encode(), expected.encode())


@lru_cache
def _jwk_client(certs_url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(certs_url, cache_jwk_set=True, lifespan=3600)


async def access_claims(token: str) -> dict[str, Any]:
    settings = get_settings()
    issuer = settings.access_issuer
    try:
        client = _jwk_client(f"{issuer}/cdn-cgi/access/certs")
        signing_key = await asyncio.to_thread(client.get_signing_key_from_jwt, token)
        return jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=settings.access_aud,
            issuer=issuer,
            options={"require": ["exp", "aud", "email"]},
        )
    except jwt.PyJWTError as e:
        raise AuthError(str(e)) from e


def _detached(session: AsyncSession, user: User) -> User:
    # A route's rollback would otherwise expire it, and reloading outside the event loop fails.
    session.expunge(user)
    return user


async def owner(session: AsyncSession) -> User:
    user = await session.get(User, OWNER_ID)
    if user is None:
        raise AuthError("The owner account is missing; restart the server to run the migration")
    return _detached(session, user)


async def user_for_email(session: AsyncSession, email: str, name: str = "") -> User:
    """Find or create the user; Access only admits the Kanidm roleradar_users group, so creating is safe."""
    email = email.strip().lower()
    is_admin = email in get_settings().admin_email_list
    query = select(User).where(func.lower(User.email) == email)
    user = await session.scalar(query)
    placeholder = await session.get(User, OWNER_ID) if user is None and is_admin else None
    if placeholder is not None and placeholder.email == PLACEHOLDER_OWNER_EMAIL:
        # Migrated before ADMIN_EMAILS was set: the first admin to log in takes over the existing data.
        placeholder.email, placeholder.name = email, name or placeholder.name
        await session.commit()
        user = placeholder
    elif user is None:
        session.add(User(email=email, name=name, is_admin=is_admin))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
        user = await session.scalar(query)
    elif user.is_admin != is_admin:
        user.is_admin = is_admin
        await session.commit()
    assert user is not None
    return _detached(session, user)


async def require_access_for_multiple_users(session: AsyncSession) -> None:
    """Without Access every request is the owner, so other accounts' data would be exposed."""
    if get_settings().access_enabled:
        return
    if await session.scalar(select(func.count()).select_from(User)) > 1:
        raise RuntimeError(
            "This database has several users but Cloudflare Access is not configured; set "
            "ROLERADAR_ACCESS_TEAM_DOMAIN and ROLERADAR_ACCESS_AUD before starting the server"
        )
