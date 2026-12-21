import asyncio
import base64
import json
import logging
from datetime import datetime
from typing import Any

from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid02
from pywebpush import WebPushException, webpush
from sqlalchemy import delete, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar import push_fcm, secrets_store
from roleradar.config import get_settings
from roleradar.models import (
    AppSetting,
    Job,
    JobStatus,
    JobStatusValue,
    NativePushToken,
    PushSubscription,
    Ranking,
    utcnow,
)

log = logging.getLogger(__name__)
VAPID_KEY = "vapid"
GONE_STATUSES = {404, 410}
SUMMARY_JOBS = 3
SEND_TIMEOUT_S = 10


def _public_key_b64(vapid: Vapid02) -> str:
    raw = vapid.public_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


async def _load_vapid(session: AsyncSession) -> tuple[Vapid02, str]:
    row = await session.get(AppSetting, VAPID_KEY)
    if row is not None:
        pem = secrets_store.decrypt(row.value["private_key"])
        vapid = Vapid02.from_pem(pem.encode())
        return vapid, row.value["public_key"]
    vapid = Vapid02()
    vapid.generate_keys()
    public_key = _public_key_b64(vapid)
    pem = vapid.private_pem().decode()
    session.add(
        AppSetting(key=VAPID_KEY, value={"private_key": secrets_store.encrypt(pem), "public_key": public_key})
    )
    await session.commit()
    return vapid, public_key


async def public_key(session: AsyncSession) -> str:
    return (await _load_vapid(session))[1]


def _send_one(subscription: PushSubscription, payload: str, vapid: Vapid02) -> None:
    webpush(
        {
            "endpoint": subscription.endpoint,
            "keys": {"p256dh": subscription.p256dh, "auth": subscription.auth},
        },
        data=payload,
        vapid_private_key=vapid,
        vapid_claims={"sub": get_settings().vapid_subject},
        timeout=SEND_TIMEOUT_S,
    )


async def send(session: AsyncSession, payload: dict[str, Any]) -> int:
    """Push to every device (Web Push and FCM); returns how many accepted. Never raises on failure."""
    return await _send_web_push(session, payload) + await push_fcm.send(session, payload)


async def _send_web_push(session: AsyncSession, payload: dict[str, Any]) -> int:
    subscriptions = list((await session.execute(select(PushSubscription))).scalars())
    if not subscriptions:
        return 0
    vapid, _ = await _load_vapid(session)
    body = json.dumps(payload)
    delivered = 0
    gone: list[int] = []
    for subscription in subscriptions:
        try:
            await asyncio.to_thread(_send_one, subscription, body, vapid)
            delivered += 1
        except WebPushException as e:
            if e.status_code in GONE_STATUSES:
                gone.append(subscription.id)
            else:
                log.warning("push to %s failed: %s", subscription.endpoint[:60], e)
        except Exception:
            log.exception("push to %s failed", subscription.endpoint[:60])
    if gone:
        await session.execute(delete(PushSubscription).where(PushSubscription.id.in_(gone)))
        await session.commit()
    return delivered


async def has_subscriptions(session: AsyncSession) -> bool:
    for model in (PushSubscription, NativePushToken):
        if (await session.scalar(select(model.id).limit(1))) is not None:
            return True
    return False


async def notify_new_matches(session: AsyncSession, run_started_at: datetime, min_fit: int) -> int:
    dismissed = exists().where(
        JobStatus.resume_id == Ranking.resume_id,
        JobStatus.job_id == Job.id,
        JobStatus.status == JobStatusValue.dismissed,
    )
    rows = (
        await session.execute(
            select(Job, Ranking.fit_score)
            .join(Ranking, Ranking.job_id == Job.id)
            .where(
                Job.notified_at.is_(None),
                Ranking.fit_score >= min_fit,
                Ranking.created_at >= run_started_at,
                ~dismissed,
            )
            .order_by(Ranking.fit_score.desc(), Job.id)
        )
    ).all()
    best: dict[int, tuple[Job, int]] = {}
    for job, fit in rows:
        best.setdefault(job.id, (job, fit))
    if not best:
        return 0
    matches = list(best.values())
    top = ", ".join(f"{job.title} @ {job.company_name} ({fit})" for job, fit in matches[:SUMMARY_JOBS])
    count = len(matches)
    await send(
        session,
        {"title": f"{count} new match{'' if count == 1 else 'es'}", "body": top, "url": "/"},
    )
    now = utcnow()
    for job, _ in matches:
        job.notified_at = now
    await session.commit()
    return count
