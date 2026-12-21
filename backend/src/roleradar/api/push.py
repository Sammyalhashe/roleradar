from fastapi import APIRouter
from sqlalchemy import delete, select

from roleradar import push
from roleradar.api.deps import CurrentUser, Session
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
async def get_key(session: Session, _: CurrentUser) -> PushKeyOut:
    return PushKeyOut(public_key=await push.public_key(session))


@router.post("/subscriptions", status_code=204)
async def subscribe(session: Session, user: CurrentUser, body: PushSubscriptionIn) -> None:
    existing = await session.scalar(
        select(PushSubscription).where(PushSubscription.endpoint == body.endpoint)
    )
    if existing is None:
        session.add(
            PushSubscription(
                user_id=user.id, endpoint=body.endpoint, p256dh=body.keys.p256dh, auth=body.keys.auth
            )
        )
    else:
        existing.p256dh, existing.auth, existing.user_id = body.keys.p256dh, body.keys.auth, user.id
    await session.commit()


@router.delete("/subscriptions", status_code=204)
async def unsubscribe(session: Session, user: CurrentUser, body: PushUnsubscribe) -> None:
    await session.execute(
        delete(PushSubscription).where(
            PushSubscription.endpoint == body.endpoint, PushSubscription.user_id == user.id
        )
    )
    await session.commit()


@router.post("/native-tokens", status_code=204)
async def register_native_token(session: Session, user: CurrentUser, body: NativePushTokenIn) -> None:
    existing = await session.scalar(select(NativePushToken).where(NativePushToken.token == body.token))
    if existing is None:
        session.add(NativePushToken(user_id=user.id, token=body.token, platform=body.platform))
    else:
        existing.last_seen_at, existing.user_id = utcnow(), user.id
    await session.commit()


@router.delete("/native-tokens", status_code=204)
async def unregister_native_token(session: Session, user: CurrentUser, body: NativePushTokenDelete) -> None:
    await session.execute(
        delete(NativePushToken).where(NativePushToken.token == body.token, NativePushToken.user_id == user.id)
    )
    await session.commit()


@router.post("/test", response_model=PushTestOut)
async def send_test(session: Session, user: CurrentUser) -> PushTestOut:
    sent = await push.send(
        session,
        user.id,
        {
            "title": "RoleRadar notifications work",
            "body": "You will be notified when new matches are found.",
            "url": "/",
        },
    )
    return PushTestOut(sent=sent)
