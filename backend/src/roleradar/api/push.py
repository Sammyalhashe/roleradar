from fastapi import APIRouter
from sqlalchemy import delete, select

from roleradar import push
from roleradar.api.deps import Session
from roleradar.models import NativePushToken, PushSubscription, utcnow
from roleradar.schemas import (
    NativePushTokenDelete,
    NativePushTokenIn,
    PushKeyOut,
    PushSubscriptionIn,
    PushTestOut,
    PushUnsubscribe,
)

router = APIRouter(prefix="/api/push", tags=["push"])


@router.get("/key", response_model=PushKeyOut)
async def get_key(session: Session) -> PushKeyOut:
    return PushKeyOut(public_key=await push.public_key(session))


@router.post("/subscriptions", status_code=204)
async def subscribe(session: Session, body: PushSubscriptionIn) -> None:
    existing = await session.scalar(
        select(PushSubscription).where(PushSubscription.endpoint == body.endpoint)
    )
    if existing is None:
        session.add(PushSubscription(endpoint=body.endpoint, p256dh=body.keys.p256dh, auth=body.keys.auth))
    else:
        existing.p256dh, existing.auth = body.keys.p256dh, body.keys.auth
    await session.commit()


@router.delete("/subscriptions", status_code=204)
async def unsubscribe(session: Session, body: PushUnsubscribe) -> None:
    await session.execute(delete(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    await session.commit()


@router.post("/native-tokens", status_code=204)
async def register_native_token(session: Session, body: NativePushTokenIn) -> None:
    existing = await session.scalar(select(NativePushToken).where(NativePushToken.token == body.token))
    if existing is None:
        session.add(NativePushToken(token=body.token, platform=body.platform))
    else:
        existing.last_seen_at = utcnow()
    await session.commit()


@router.delete("/native-tokens", status_code=204)
async def unregister_native_token(session: Session, body: NativePushTokenDelete) -> None:
    await session.execute(delete(NativePushToken).where(NativePushToken.token == body.token))
    await session.commit()


@router.post("/test", response_model=PushTestOut)
async def send_test(session: Session) -> PushTestOut:
    sent = await push.send(
        session,
        {
            "title": "RoleRadar notifications work",
            "body": "You will be notified when new matches are found.",
            "url": "/",
        },
    )
    return PushTestOut(sent=sent)
