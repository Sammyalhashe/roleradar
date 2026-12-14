import base64
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import http_ece
import httpx
import pytest
import requests
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pywebpush import WebPushException
from sqlalchemy import select

from roleradar import db, push
from roleradar.ai.providers import ProviderConfig, build_provider
from roleradar.api.deps import save_app_settings
from roleradar.config import get_settings
from roleradar.models import (
    AppSetting,
    Job,
    JobStatus,
    Provider,
    PushSubscription,
    Ranking,
    Resume,
    SyncRun,
)
from roleradar.schemas import AppSettingsOut, SyncRequest
from roleradar.sync import orchestrator


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _client_keys() -> tuple[ec.EllipticCurvePrivateKey, dict[str, str]]:
    private = ec.generate_private_key(ec.SECP256R1())
    public = private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return private, {"p256dh": _b64url(public), "auth": _b64url(b"0123456789abcdef")}


def _subscription_body(endpoint: str = "https://push.example/send/1") -> dict:
    return {"endpoint": endpoint, "keys": _client_keys()[1]}


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLERADAR_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ROLERADAR_SECRET_KEY", raising=False)
    get_settings.cache_clear()
    db.init_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    await db.create_all()
    from roleradar.main import create_app

    app = create_app(frontend_dist=tmp_path / "no-dist")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c
    await db.dispose_engine()
    get_settings.cache_clear()


@pytest.fixture
def sent(monkeypatch) -> list[dict]:
    calls: list[dict] = []

    def fake_webpush(subscription_info, data=None, **kwargs):
        calls.append({"endpoint": subscription_info["endpoint"], "data": json.loads(data), **kwargs})

    monkeypatch.setattr(push, "webpush", fake_webpush)
    return calls


async def _subscribe(session, endpoint: str = "https://push.example/send/1") -> None:
    session.add(PushSubscription(endpoint=endpoint, p256dh="p", auth="a"))
    await session.commit()


async def _ranked_job(
    session, title: str, fit: int, *, ranked_at: datetime | None = None, notified: bool = False
) -> Job:
    resume = await session.scalar(select(Resume))
    if resume is None:
        resume = Resume(
            label="R",
            filename="r.md",
            file_type="md",
            file_path="/dev/null",
            extracted_text="x",
            content_hash="r",
        )
        session.add(resume)
    job = Job(
        company_name="Acme",
        source="greenhouse",
        canonical_url=f"https://acme.example/{title}",
        title=title,
        normalized_title=title.lower(),
        content_hash="h",
        notified_at=datetime.now(UTC) if notified else None,
    )
    session.add(job)
    await session.flush()
    session.add(
        Ranking(
            resume_id=resume.id,
            job_id=job.id,
            resume_hash="rh",
            job_hash="h",
            provider="local",
            model="m",
            fit_score=fit,
            verdict="Worth Applying",
            created_at=ranked_at or datetime.now(UTC),
        )
    )
    await session.commit()
    return job


async def test_vapid_key_is_stable_and_private_half_is_encrypted_when_secret_key_set(client, monkeypatch):
    monkeypatch.setenv("ROLERADAR_SECRET_KEY", Fernet.generate_key().decode())
    get_settings.cache_clear()

    first = (await client.get("/api/push/key")).json()["public_key"]
    second = (await client.get("/api/push/key")).json()["public_key"]

    assert first == second
    assert len(base64.urlsafe_b64decode(first + "==")) == 65
    async with db.sessionmaker()() as s:
        stored = (await s.get(AppSetting, "vapid")).value
    assert stored["private_key"].startswith("fernet:")
    assert "BEGIN" not in json.dumps(stored)


async def test_subscribe_upserts_by_endpoint_and_unsubscribe_removes(client):
    body = _subscription_body()
    assert (await client.post("/api/push/subscriptions", json=body)).status_code == 204
    rotated = {"endpoint": body["endpoint"], "keys": _client_keys()[1]}
    assert (await client.post("/api/push/subscriptions", json=rotated)).status_code == 204

    async with db.sessionmaker()() as s:
        rows = list((await s.execute(select(PushSubscription))).scalars())
    assert [(r.endpoint, r.p256dh) for r in rows] == [(body["endpoint"], rotated["keys"]["p256dh"])]

    resp = await client.request("DELETE", "/api/push/subscriptions", json={"endpoint": body["endpoint"]})
    assert resp.status_code == 204
    async with db.sessionmaker()() as s:
        assert (await s.execute(select(PushSubscription))).first() is None


async def test_test_push_reports_how_many_devices_were_reached(client, sent):
    await client.post("/api/push/subscriptions", json=_subscription_body("https://push.example/send/1"))
    await client.post("/api/push/subscriptions", json=_subscription_body("https://push.example/send/2"))

    resp = await client.post("/api/push/test")

    assert resp.json() == {"sent": 2}
    assert {c["data"]["title"] for c in sent} == {"RoleRadar notifications work"}


async def test_notify_sends_one_summary_for_a_new_strong_match_and_marks_it(client, sent):
    run_started = datetime.now(UTC) - timedelta(minutes=1)
    async with db.sessionmaker()() as s:
        await _subscribe(s)
        strong = await _ranked_job(s, "Strong", 90)

        count = await push.notify_new_matches(s, run_started, min_fit=80)

        assert count == 1
        assert (await s.get(Job, strong.id)).notified_at is not None
    [call] = sent
    assert call["data"]["title"] == "1 new match"
    assert call["data"]["body"] == "Strong @ Acme (90)"
    assert call["data"]["url"] == "/"

    async with db.sessionmaker()() as s:
        assert await push.notify_new_matches(s, run_started, min_fit=80) == 0
    assert len(sent) == 1


async def test_notify_skips_low_fit_old_rankings_notified_and_dismissed_jobs(client, sent):
    run_started = datetime.now(UTC)
    async with db.sessionmaker()() as s:
        await _subscribe(s)
        await _ranked_job(s, "Weak", 70)
        await _ranked_job(s, "Backlog", 95, ranked_at=run_started - timedelta(days=1))
        await _ranked_job(s, "Done", 95, notified=True)
        dismissed = await _ranked_job(s, "Dismissed", 95)
        resume = await s.scalar(select(Resume))
        s.add(JobStatus(resume_id=resume.id, job_id=dismissed.id, status="dismissed"))
        await s.commit()

        assert await push.notify_new_matches(s, run_started, min_fit=80) == 0
    assert sent == []


async def test_notify_lists_only_the_top_three_in_a_single_push(client, sent):
    run_started = datetime.now(UTC) - timedelta(minutes=1)
    async with db.sessionmaker()() as s:
        await _subscribe(s)
        for title, fit in [("A", 81), ("B", 99), ("C", 85), ("D", 90)]:
            await _ranked_job(s, title, fit)

        assert await push.notify_new_matches(s, run_started, min_fit=80) == 4
    [call] = sent
    assert call["data"]["title"] == "4 new matches"
    assert call["data"]["body"] == "B @ Acme (99), D @ Acme (90), C @ Acme (85)"


@pytest.mark.parametrize("status", [404, 410])
async def test_gone_subscription_is_deleted_and_other_errors_are_swallowed(client, monkeypatch, status):
    def failing(subscription_info, **_):
        gone = subscription_info["endpoint"].endswith("/gone")
        response = SimpleNamespace(status_code=status if gone else 500, text="", headers={})
        raise WebPushException("boom", response=response)

    monkeypatch.setattr(push, "webpush", failing)
    async with db.sessionmaker()() as s:
        await _subscribe(s, "https://push.example/gone")
        await _subscribe(s, "https://push.example/flaky")

        assert await push.send(s, {"title": "t"}) == 0

        endpoints = set((await s.execute(select(PushSubscription.endpoint))).scalars())
    assert endpoints == {"https://push.example/flaky"}


def idle_provider():
    return build_provider(ProviderConfig(type="local", model="m"))


async def test_sync_survives_a_raising_sender(client, monkeypatch):
    async def fake_rank(*_args, **_kwargs):
        async with db.sessionmaker()() as s:
            await _ranked_job(s, "Strong", 90)

    async def exploding(*_args, **_kwargs):
        raise RuntimeError("push service down")

    monkeypatch.setattr(orchestrator, "_rank", fake_rank)
    monkeypatch.setattr(orchestrator, "build_provider", lambda config: idle_provider())
    monkeypatch.setattr(push, "notify_new_matches", exploding)
    async with db.sessionmaker()() as s:
        s.add(Provider(type="openai", name="OA", model="m", is_active=True))
        run = SyncRun(options={}, status="running", phase="queued", stats={}, log=[])
        s.add(run)
        await _subscribe(s)

    await orchestrator._run(run.id, SyncRequest(scrape=False, discover=False, rank=True))

    async with db.sessionmaker()() as s:
        assert (await s.get(SyncRun, run.id)).status == "succeeded"


async def test_sync_does_not_push_when_notifications_are_off(client, monkeypatch, sent):
    async def fake_rank(*_args, **_kwargs):
        async with db.sessionmaker()() as s:
            await _ranked_job(s, "Strong", 90)

    monkeypatch.setattr(orchestrator, "_rank", fake_rank)
    monkeypatch.setattr(orchestrator, "build_provider", lambda config: idle_provider())
    async with db.sessionmaker()() as s:
        s.add(Provider(type="openai", name="OA", model="m", is_active=True))
        run = SyncRun(options={}, status="running", phase="queued", stats={}, log=[])
        s.add(run)
        await _subscribe(s)
        await save_app_settings(s, AppSettingsOut(notify_min_fit=None))

    await orchestrator._run(run.id, SyncRequest(scrape=False, discover=False, rank=True))

    assert sent == []


async def test_sync_sends_the_summary_push_after_ranking(client, monkeypatch, sent):
    async def fake_rank(*_args, **_kwargs):
        async with db.sessionmaker()() as s:
            await _ranked_job(s, "Strong", 90)

    monkeypatch.setattr(orchestrator, "_rank", fake_rank)
    monkeypatch.setattr(orchestrator, "build_provider", lambda config: idle_provider())
    async with db.sessionmaker()() as s:
        s.add(Provider(type="openai", name="OA", model="m", is_active=True))
        run = SyncRun(options={}, status="running", phase="queued", stats={}, log=[])
        s.add(run)
        await _subscribe(s)

    await orchestrator._run(run.id, SyncRequest(scrape=False, discover=False, rank=True))

    assert [c["data"]["title"] for c in sent] == ["1 new match"]


async def test_payload_is_really_encrypted_for_the_browser_keypair(client, monkeypatch):
    private, keys = _client_keys()
    posted: list[dict] = []

    def fake_post(url, data=None, headers=None, timeout=None):
        posted.append({"url": url, "body": data, "headers": {k.lower(): v for k, v in headers.items()}})
        return SimpleNamespace(status_code=201, text="", headers={}, reason="Created")

    monkeypatch.setattr(requests, "post", fake_post)
    async with db.sessionmaker()() as s:
        s.add(
            PushSubscription(endpoint="https://push.example/send/9", p256dh=keys["p256dh"], auth=keys["auth"])
        )
        await s.commit()

        assert await push.send(s, {"title": "hello", "body": "world"}) == 1

    [request] = posted
    assert request["headers"]["authorization"].startswith("vapid ")
    plaintext = http_ece.decrypt(
        request["body"],
        private_key=private,
        auth_secret=base64.urlsafe_b64decode(keys["auth"] + "=="),
    )
    assert json.loads(plaintext) == {"title": "hello", "body": "world"}


async def test_app_settings_default_to_notifying_at_fit_80_and_can_be_turned_off(client):
    assert (await client.get("/api/settings")).json()["notify_min_fit"] == 80

    off = (await client.get("/api/settings")).json() | {"notify_min_fit": None}
    assert (await client.put("/api/settings", json=off)).json()["notify_min_fit"] is None
    assert (await client.put("/api/settings", json=off | {"notify_min_fit": 101})).status_code == 422
