import hashlib
import json
import time
from datetime import UTC, datetime

import httpx
import jwt
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import Boolean, Column, DateTime, Integer, MetaData, String, Table, Text, func, select, text

from roleradar import db, push
from roleradar.ai.providers.base import LLMProvider, ProviderConfig
from roleradar.ai.providers.common import ProviderHTTPError, check_response
from roleradar.auth import PLACEHOLDER_OWNER_EMAIL, scheduler_token
from roleradar.config import get_settings
from roleradar.ingest import upsert_postings
from roleradar.ingest.upsert import UpsertStats
from roleradar.migrate import migrate_to_multiuser
from roleradar.models import (
    OWNER_ID,
    ApplyKit,
    AppSetting,
    Company,
    CoverLetter,
    InterviewPrep,
    InterviewPrepFocus,
    Job,
    JobFilter,
    JobStatus,
    Provider,
    PushSubscription,
    Ranking,
    Resume,
    SyncRun,
    User,
    UserCompany,
    VerifyStatus,
)
from roleradar.schemas import SyncRequest
from roleradar.scrapers.base import RawPosting
from roleradar.sync import orchestrator

AUD = "roleradar-aud"
TEAM = "https://team.example"
OWNER_EMAIL = "owner@example.com"
KID_EMAIL = "kid@example.com"
SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWKS = {
    "keys": [
        {
            **jwt.algorithms.RSAAlgorithm.to_jwk(SIGNING_KEY.public_key(), as_dict=True),
            "kid": "k1",
            "use": "sig",
        }
    ]
}
LONG_DESCRIPTION = "Build low-latency trading systems in C++ and own them end to end. " * 5


def access_token(email: str, *, aud: str = AUD, expires_in: int = 300, key=SIGNING_KEY) -> str:
    now = int(time.time())
    claims = {"email": email, "aud": aud, "iss": TEAM, "sub": email, "iat": now, "exp": now + expires_in}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


def as_user(email: str) -> dict[str, str]:
    return {"Cf-Access-Jwt-Assertion": access_token(email)}


OWNER, KID = as_user(OWNER_EMAIL), as_user(KID_EMAIL)


async def _app_client(tmp_path, monkeypatch, env: dict[str, str]):
    monkeypatch.setenv("ROLERADAR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ROLERADAR_SECRET_KEY", Fernet.generate_key().decode())
    for name in (
        "ROLERADAR_ACCESS_TEAM_DOMAIN",
        "ROLERADAR_ACCESS_AUD",
        "ROLERADAR_ADMIN_EMAILS",
        "ROLERADAR_MCP_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", lambda self: JWKS)
    get_settings.cache_clear()
    db.init_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    await db.create_all()
    from roleradar.main import create_app

    app = create_app(frontend_dist=tmp_path / "no-dist")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.fixture
async def client(tmp_path, monkeypatch):
    env = {
        "ROLERADAR_ACCESS_TEAM_DOMAIN": TEAM,
        "ROLERADAR_ACCESS_AUD": AUD,
        "ROLERADAR_ADMIN_EMAILS": OWNER_EMAIL,
    }
    async with await _app_client(tmp_path, monkeypatch, env) as c:
        yield c
    await orchestrator_idle()
    await db.dispose_engine()
    get_settings.cache_clear()


@pytest.fixture
async def solo(tmp_path, monkeypatch):
    async with await _app_client(tmp_path, monkeypatch, {}) as c:
        yield c
    await db.dispose_engine()
    get_settings.cache_clear()


async def orchestrator_idle() -> None:
    if orchestrator._current is not None and not orchestrator._current[1].done():
        orchestrator._current[1].cancel()


async def user_id(client, headers) -> int:
    resp = await client.get("/api/me", headers=headers)
    assert resp.status_code == 200, resp.text
    async with db.sessionmaker()() as s:
        return await s.scalar(select(User.id).where(User.email == resp.json()["email"]))


async def upload(client, headers, label: str) -> dict:
    resp = await client.post(
        "/api/resumes",
        headers=headers,
        data={"label": label},
        files={"file": (f"{label}.md", f"# {label}\n\nSenior C++ engineer.".encode(), "text/markdown")},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def follow(client, headers, name: str = "Acme", slug: str = "acme", category: str = "Trading") -> dict:
    body = {"name": name, "category": category, "ats_type": "greenhouse", "slug": slug}
    resp = await client.post("/api/companies", headers=headers, json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def add_job(title: str, *, company_id: int | None = None, discovered_for: int | None = None) -> int:
    async with db.sessionmaker()() as s:
        job = Job(
            company_id=company_id,
            company_name="Acme",
            source="greenhouse" if company_id else "ai_discovery",
            canonical_url=f"https://acme.example/{title}",
            title=title,
            normalized_title=title.lower(),
            location="New York, NY",
            description=LONG_DESCRIPTION,
            content_hash=hashlib.sha256(title.encode()).hexdigest(),
            discovered_for_user_id=discovered_for,
        )
        s.add(job)
        await s.commit()
        return job.id


async def job_titles(client, headers, resume_id: int, **params) -> list[str]:
    resp = await client.get(f"/api/resumes/{resume_id}/jobs", headers=headers, params=params)
    assert resp.status_code == 200, resp.text
    return [j["title"] for j in resp.json()["items"]]


# --- identity -----------------------------------------------------------------------------------------


async def test_valid_token_maps_to_a_user_created_on_first_sight(client):
    first = await client.get("/api/me", headers=KID)
    assert first.status_code == 200
    assert first.json() == {"email": KID_EMAIL, "name": "", "is_admin": False}
    again = await client.get("/api/me", headers=as_user(KID_EMAIL.upper()))
    assert again.json()["email"] == KID_EMAIL
    async with db.sessionmaker()() as s:
        assert await s.scalar(select(func.count()).select_from(User).where(User.email == KID_EMAIL)) == 1


async def test_admin_email_is_the_owner(client):
    me = (await client.get("/api/me", headers=OWNER)).json()
    assert me["is_admin"] is True and me["email"] == OWNER_EMAIL
    assert await user_id(client, OWNER) == OWNER_ID


async def test_first_admin_login_claims_the_placeholder_owner(client):
    async with db.sessionmaker()() as s:
        (await s.get(User, OWNER_ID)).email = PLACEHOLDER_OWNER_EMAIL
        await s.commit()
    me = (await client.get("/api/me", headers=OWNER)).json()
    assert me["is_admin"] is True and me["email"] == OWNER_EMAIL
    assert await user_id(client, OWNER) == OWNER_ID
    async with db.sessionmaker()() as s:
        assert await s.scalar(select(func.count()).select_from(User)) == 1


async def test_non_admin_never_claims_the_placeholder_owner(client):
    async with db.sessionmaker()() as s:
        (await s.get(User, OWNER_ID)).email = PLACEHOLDER_OWNER_EMAIL
        await s.commit()
    assert await user_id(client, KID) != OWNER_ID


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Cf-Access-Jwt-Assertion": "not-a-jwt"},
        {"Cf-Access-Jwt-Assertion": access_token(KID_EMAIL, aud="someone-else")},
        {"Cf-Access-Jwt-Assertion": access_token(KID_EMAIL, expires_in=-60)},
        {"Cf-Access-Jwt-Assertion": access_token(KID_EMAIL, key=OTHER_KEY)},
    ],
    ids=["missing", "garbage", "wrong-audience", "expired", "wrong-key"],
)
async def test_bad_or_missing_tokens_are_rejected(client, headers):
    for path in ("/api/me", "/api/resumes", "/api/settings", "/api/companies", "/api/providers/types"):
        assert (await client.get(path, headers=headers)).status_code == 401


async def test_without_access_settings_every_request_is_the_owner(solo):
    me = (await solo.get("/api/me")).json()
    assert me == {"email": "owner@localhost", "name": "Owner", "is_admin": True}
    resume = await upload(solo, {}, "Solo")
    async with db.sessionmaker()() as s:
        assert (await s.get(Resume, resume["id"])).user_id == OWNER_ID


async def test_scheduler_token_acts_as_the_system(client):
    good = {"Authorization": f"Bearer {scheduler_token()}"}
    assert (await client.get("/api/admin/settings", headers=good)).status_code == 200
    assert (await client.get("/api/resumes", headers=good)).status_code == 403
    bad = {"Authorization": "Bearer nope"}
    assert (await client.get("/api/admin/settings", headers=bad)).status_code == 401
    assert (await client.get("/api/admin/settings", headers={**bad, **OWNER})).status_code == 401


async def test_scheduler_sends_its_token_and_reads_the_admin_interval():
    from roleradar import scheduler

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"sync_interval_minutes": 15})

    get_settings.cache_clear()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://api", headers=scheduler.auth_headers()
    ) as c:
        assert await scheduler._interval_minutes(c) == 15
    assert seen[0].url.path == "/api/admin/settings"


# --- admin routes ---------------------------------------------------------------------------------------


async def test_non_admins_get_403_on_admin_routes(client):
    assert (await client.get("/api/admin/settings", headers=KID)).status_code == 403
    assert (await client.put("/api/admin/settings", headers=KID, json={})).status_code == 403
    cli = {"type": "claude_cli", "name": "C", "model": "sonnet"}
    assert (await client.post("/api/providers", headers=KID, json=cli)).status_code == 403
    assert (await client.post("/api/providers/test", headers=KID, json=cli)).status_code == 403

    put = await client.put("/api/admin/settings", headers=OWNER, json={"sync_interval_minutes": 30})
    assert put.status_code == 200 and put.json()["sync_interval_minutes"] == 30
    assert (await client.get("/api/admin/settings", headers=OWNER)).json()["sync_interval_minutes"] == 30


async def test_user_settings_are_per_user(client):
    resp = await client.put("/api/settings", headers=KID, json={"comp_baseline": 90_000})
    assert resp.status_code == 200 and "sync_interval_minutes" not in resp.json()
    assert (await client.get("/api/settings", headers=KID)).json()["comp_baseline"] == 90_000
    assert (await client.get("/api/settings", headers=OWNER)).json()["comp_baseline"] != 90_000

    await client.put("/api/applicant-profile", headers=KID, json={"first_name": "Kid"})
    assert (await client.get("/api/applicant-profile", headers=OWNER)).json()["first_name"] == ""


# --- isolation ------------------------------------------------------------------------------------------


async def test_another_user_gets_404_on_everything_the_owner_has(client):
    resume = await upload(client, OWNER, "Owner CV")
    rid = resume["id"]
    company = await follow(client, OWNER)
    job = await add_job("Owner Role", company_id=company["id"])
    provider = await client.post(
        "/api/providers", headers=OWNER, json={"type": "local", "name": "L", "model": "m", "api_key": "k"}
    )
    pid = provider.json()["id"]
    async with db.sessionmaker()() as s:
        s.add(CoverLetter(job_id=job, resume_id=rid, status="ready", body="Dear"))
        s.add(ApplyKit(job_id=job, resume_id=rid, status="ready"))
        s.add(JobStatus(resume_id=rid, job_id=job, status="saved"))
        await s.commit()
    assert await job_titles(client, OWNER, rid) == ["Owner Role"]

    for method, path in [
        ("GET", f"/api/resumes/{rid}"),
        ("GET", f"/api/resumes/{rid}/file"),
        ("PATCH", f"/api/resumes/{rid}"),
        ("DELETE", f"/api/resumes/{rid}"),
        ("GET", f"/api/resumes/{rid}/jobs"),
        ("GET", f"/api/resumes/{rid}/jobs/{job}"),
        ("PUT", f"/api/resumes/{rid}/jobs/{job}/status"),
        ("PUT", f"/api/resumes/{rid}/jobs/{job}/feedback"),
        ("GET", f"/api/resumes/{rid}/jobs/{job}/cover-letter"),
        ("GET", f"/api/resumes/{rid}/jobs/{job}/cover-letter/download"),
        ("GET", f"/api/resumes/{rid}/jobs/{job}/apply-kit"),
        ("GET", f"/api/resumes/{rid}/jobs/{job}/prep"),
        ("PATCH", f"/api/providers/{pid}"),
        ("DELETE", f"/api/providers/{pid}"),
        ("POST", f"/api/providers/{pid}/activate"),
        ("POST", f"/api/providers/{pid}/test"),
        ("PATCH", f"/api/companies/{company['id']}"),
        ("DELETE", f"/api/companies/{company['id']}"),
    ]:
        body = {"status": "applied", "rating": "up"} if method in ("PUT", "PATCH") else None
        resp = await client.request(method, path, headers=KID, json=body)
        assert resp.status_code == 404, (method, path, resp.status_code, resp.text)

    reorder = await client.post("/api/resumes/reorder", headers=KID, json={"resume_ids": [rid]})
    assert reorder.status_code == 404
    assert (await client.get("/api/resumes", headers=KID)).json() == []
    assert (await client.get("/api/providers", headers=KID)).json() == []
    assert (await client.get("/api/companies", headers=KID)).json() == []
    status = (await client.get("/api/status", headers=KID)).json()
    assert (status["ai_configured"], status["resume_count"], status["company_count"]) == (False, 0, 0)
    async with db.sessionmaker()() as s:
        assert (await s.get(JobStatus, (rid, job))).status == "saved"
        assert await s.get(Resume, rid) is not None


async def test_another_user_does_not_see_the_owners_jobs_or_discoveries(client):
    owner = await user_id(client, OWNER)
    company = await follow(client, OWNER)
    await add_job("Followed Role", company_id=company["id"])
    discovered = await add_job("Discovered Role", discovered_for=owner)
    kid_resume = await upload(client, KID, "Kid CV")
    owner_resume = await upload(client, OWNER, "Owner CV")

    assert await job_titles(client, KID, kid_resume["id"]) == []
    assert sorted(await job_titles(client, OWNER, owner_resume["id"])) == ["Discovered Role", "Followed Role"]
    hidden = await client.get(f"/api/resumes/{kid_resume['id']}/jobs/{discovered}", headers=KID)
    assert hidden.status_code == 404
    assert (await client.get(f"/api/jobs/{discovered}/contacts", headers=KID)).status_code == 404

    shared = await follow(client, KID, category="Mine")
    assert shared["id"] == company["id"] and shared["category"] == "Mine"
    assert await job_titles(client, KID, kid_resume["id"]) == ["Followed Role"]
    owner_view = (await client.get("/api/companies", headers=OWNER)).json()
    assert [c["category"] for c in owner_view] == ["Trading"]

    assert (await client.delete(f"/api/companies/{company['id']}", headers=KID)).status_code == 204
    assert await job_titles(client, KID, kid_resume["id"]) == []
    assert len((await client.get("/api/companies", headers=OWNER)).json()) == 1


async def test_new_user_can_add_the_starter_watchlist(client):
    resp = await client.post("/api/companies/starter", headers=KID)
    assert resp.status_code == 200 and resp.json()["subscribed"] > 10
    assert len((await client.get("/api/companies", headers=KID)).json()) == resp.json()["subscribed"]
    again = await client.post("/api/companies/starter", headers=KID)
    assert again.json()["subscribed"] == 0


async def test_push_test_send_reaches_only_the_callers_devices(client, monkeypatch):
    endpoints: list[str] = []
    monkeypatch.setattr(push, "webpush", lambda info, **kwargs: endpoints.append(info["endpoint"]))
    for headers, endpoint in ((OWNER, "https://push.example/owner"), (KID, "https://push.example/kid")):
        body = {"endpoint": endpoint, "keys": {"p256dh": "p", "auth": "a"}}
        assert (await client.post("/api/push/subscriptions", headers=headers, json=body)).status_code == 204

    assert (await client.post("/api/push/test", headers=KID)).json() == {"sent": 1}
    assert endpoints == ["https://push.example/kid"]


# --- per-user prefilter ---------------------------------------------------------------------------------


async def test_prefilter_and_override_are_per_user(client):
    company = await follow(client, OWNER)
    await follow(client, KID)
    await client.put("/api/settings", headers=OWNER, json={"prefilter_target_locations": ["new york"]})
    owner_resume, kid_resume = await upload(client, OWNER, "O"), await upload(client, KID, "K")
    owner, kid = await user_id(client, OWNER), await user_id(client, KID)

    posting = RawPosting(
        source="greenhouse",
        company_name="Acme",
        title="Senior Software Engineer",
        url="https://acme.example/london",
        location="London, UK",
        description=LONG_DESCRIPTION,
    )
    async with db.sessionmaker()() as s:
        await upsert_postings(s, await s.get(Company, company["id"]), [posting])
        job = await s.scalar(select(Job.id))
        assert not (await s.get(JobFilter, (owner, job))).passed
        assert (await s.get(JobFilter, (kid, job))).passed

    assert await job_titles(client, OWNER, owner_resume["id"]) == []
    assert await job_titles(client, KID, kid_resume["id"]) == ["Senior Software Engineer"]

    resp = await client.put(f"/api/jobs/{job}/prefilter-override", headers=OWNER, json={"override": True})
    assert resp.status_code == 204
    assert await job_titles(client, OWNER, owner_resume["id"]) == ["Senior Software Engineer"]
    async with db.sessionmaker()() as s:
        assert (await s.get(JobFilter, (owner, job))).override
        assert not (await s.get(JobFilter, (kid, job))).override
    other = await client.put("/api/jobs/999/prefilter-override", headers=KID, json={"override": True})
    assert other.status_code == 404


# --- sync -----------------------------------------------------------------------------------------------


class TrackingProvider(LLMProvider):
    def __init__(self, model: str, fail_with: Exception | None = None):
        super().__init__(ProviderConfig(type="local", model=model, concurrency=1))
        self.ranked: list[str] = []
        self.fail_with = fail_with

    async def test_connection(self):
        raise NotImplementedError

    async def run_agent(self, system, user, tools, max_steps=8):
        raise NotImplementedError

    async def complete_json(self, system, user, json_schema):
        if self.fail_with:
            raise self.fail_with
        self.ranked.append(next(line for line in user.splitlines() if line.startswith("## Resume:")))
        return {
            "fit_score": 90,
            "verdict": "Strong Target",
            "comp_reality_check": "ok",
            "comp_viability": 0.9,
            "why_it_fits_this_resume": "fits",
            "buzzword_decode": [],
            "missing_or_watchouts": [],
        }


def payment_required() -> ProviderHTTPError:
    with pytest.raises(ProviderHTTPError) as caught:
        check_response(httpx.Response(402, text='{"error":"Insufficient USD or Diem balance"}'))
    return caught.value


async def _two_users_with_providers(client, owner_model: str, kid_model: str):
    owner_body = {
        "type": "local",
        "name": owner_model,
        "model": owner_model,
        "base_url": "http://llm.test/v1",
    }
    kid_body = {"type": "openrouter", "name": kid_model, "model": kid_model, "api_key": "k"}
    for headers, body in ((OWNER, owner_body), (KID, kid_body)):
        assert (await client.post("/api/providers", headers=headers, json=body)).status_code == 201
    company = await follow(client, OWNER)
    await follow(client, KID)
    await add_job("Shared Role", company_id=company["id"])
    await upload(client, OWNER, "Owner CV")
    await upload(client, KID, "Kid CV")


async def _scheduled_run(request: SyncRequest) -> SyncRun:
    async with db.sessionmaker()() as s:
        run = SyncRun(options=request.model_dump(), status="running", phase="queued", stats={}, log=[])
        s.add(run)
        await s.commit()
    await orchestrator._run(run.id, request)
    async with db.sessionmaker()() as s:
        return await s.get(SyncRun, run.id)


RANK_ONLY = SyncRequest(scrape=False, discover=False, rank=True)


async def test_scheduled_run_ranks_each_user_with_their_own_provider(client, monkeypatch):
    providers = {"owner-model": TrackingProvider("owner-model"), "kid-model": TrackingProvider("kid-model")}
    monkeypatch.setattr(orchestrator, "build_provider", lambda config: providers[config.model])
    await _two_users_with_providers(client, "owner-model", "kid-model")

    run = await _scheduled_run(RANK_ONLY)

    assert run.status == "succeeded", run.log
    assert providers["owner-model"].ranked == ['## Resume: "Owner CV"']
    assert providers["kid-model"].ranked == ['## Resume: "Kid CV"']


async def test_one_users_fatal_provider_error_does_not_stop_the_others(client, monkeypatch):
    providers = {
        "owner-model": TrackingProvider("owner-model", fail_with=payment_required()),
        "kid-model": TrackingProvider("kid-model"),
    }
    monkeypatch.setattr(orchestrator, "build_provider", lambda config: providers[config.model])
    await _two_users_with_providers(client, "owner-model", "kid-model")

    run = await _scheduled_run(RANK_ONLY)

    assert providers["kid-model"].ranked == ['## Resume: "Kid CV"']
    assert run.status == "failed" and "insufficient balance" in run.error
    kid_view = (await client.get(f"/api/sync/{run.id}", headers=KID)).json()
    assert (kid_view["status"], kid_view["error"]) == ("succeeded", None)
    assert "user_errors" not in kid_view["stats"]
    assert not any("insufficient balance" in line for line in kid_view["log"])
    owner_logs = (await client.get(f"/api/sync/{run.id}", headers=OWNER)).json()["log"]
    assert any("insufficient balance" in line for line in owner_logs)


async def test_manual_sync_is_limited_to_the_callers_resumes(client, monkeypatch):
    providers = {"owner-model": TrackingProvider("owner-model"), "kid-model": TrackingProvider("kid-model")}
    monkeypatch.setattr(orchestrator, "build_provider", lambda config: providers[config.model])
    await _two_users_with_providers(client, "owner-model", "kid-model")
    monkeypatch.setattr(orchestrator, "_require_credit", _no_credit_check)

    resp = await client.post("/api/sync", headers=KID, json=RANK_ONLY.model_dump())
    assert resp.status_code == 202, resp.text
    await orchestrator._current[1]

    assert providers["kid-model"].ranked == ['## Resume: "Kid CV"']
    assert providers["owner-model"].ranked == []
    async with db.sessionmaker()() as s:
        assert (await s.get(SyncRun, resp.json()["id"])).user_id == await user_id(client, KID)


async def _no_credit_check(user_id: int) -> None:
    return None


async def test_new_match_notifications_go_only_to_that_users_devices(client, monkeypatch):
    endpoints: list[str] = []
    monkeypatch.setattr(push, "webpush", lambda info, **kwargs: endpoints.append(info["endpoint"]))
    providers = {"owner-model": TrackingProvider("owner-model"), "kid-model": TrackingProvider("kid-model")}
    monkeypatch.setattr(orchestrator, "build_provider", lambda config: providers[config.model])
    await _two_users_with_providers(client, "owner-model", "kid-model")
    await client.put("/api/settings", headers=KID, json={"notify_min_fit": None})
    body = {"endpoint": "https://push.example/owner", "keys": {"p256dh": "p", "auth": "a"}}
    await client.post("/api/push/subscriptions", headers=OWNER, json=body)
    body = {"endpoint": "https://push.example/kid", "keys": {"p256dh": "p", "auth": "a"}}
    await client.post("/api/push/subscriptions", headers=KID, json=body)

    await _scheduled_run(RANK_ONLY)

    assert endpoints == ["https://push.example/owner"]
    async with db.sessionmaker()() as s:
        notified = (await s.scalars(select(JobStatus).where(JobStatus.notified_at.is_not(None)))).all()
        owner_resumes = set((await s.scalars(select(Resume.id).where(Resume.user_id == OWNER_ID))).all())
    assert {row.resume_id for row in notified} == owner_resumes


# --- migration ------------------------------------------------------------------------------------------


def _legacy_metadata() -> MetaData:
    """The tables whose shape changes, as they were before multi-user accounts."""
    legacy = MetaData()
    Table("app_settings", legacy, Column("key", String(100), primary_key=True), Column("value", Text))
    Table(
        "resumes",
        legacy,
        Column("id", Integer, primary_key=True),
        *(Column(name, String) for name in ("label", "filename", "file_type", "file_path", "content_hash")),
        Column("extracted_text", Text),
        Column("track_tags", Text),
        Column("standing_context", Text),
        Column("tab_order", Integer),
        Column("active", Boolean),
        Column("created_at", DateTime),
        Column("updated_at", DateTime),
    )
    Table(
        "companies",
        legacy,
        Column("id", Integer, primary_key=True),
        *(
            Column(name, String)
            for name in ("name", "category", "ats_type", "slug", "priority", "verify_status")
        ),
        Column("enabled", Boolean),
    )
    Table(
        "jobs",
        legacy,
        Column("id", Integer, primary_key=True),
        Column("company_id", Integer),
        *(
            Column(name, String)
            for name in ("company_name", "source", "canonical_url", "title", "normalized_title", "location")
        ),
        *(Column(name, String) for name in ("work_mode", "description", "content_hash", "prefilter_reason")),
        Column("tech_keywords", Text),
        Column("prefilter_passed", Boolean),
        Column("prefilter_override", Boolean),
        Column("first_seen_at", DateTime),
        Column("last_seen_at", DateTime),
        Column("notified_at", DateTime),
    )
    Table(
        "providers",
        legacy,
        Column("id", Integer, primary_key=True),
        *(Column(name, String) for name in ("type", "name", "model")),
        Column("web_search", Boolean),
        Column("timeout_s", Integer),
        Column("concurrency", Integer),
        Column("extra", Text),
        Column("is_active", Boolean),
    )
    Table(
        "job_status",
        legacy,
        Column("resume_id", Integer, primary_key=True),
        Column("job_id", Integer, primary_key=True),
        Column("status", String),
        Column("updated_at", DateTime),
    )
    return legacy


LEGACY_ROWS = [
    """INSERT INTO app_settings VALUES ('app', '{"searxng_url": "http://searx", "comp_baseline": 333000,
       "sync_interval_minutes": 60, "prefilter_target_locations": ["new york"]}')""",
    """INSERT INTO app_settings VALUES ('applicant_profile', '{"first_name": "Sam"}')""",
    """INSERT INTO resumes VALUES (1, 'CV', 'cv.md', 'md', '/dev/null', 'h', 'text', '[]', '', 0, 1,
       '2026-01-01', '2026-01-01')""",
    "INSERT INTO companies VALUES (1, 'Acme', 'Trading', 'greenhouse', 'acme', 'high', 'ok', 1)",
    "INSERT INTO companies VALUES (2, 'Quiet', 'Other', 'lever', 'quiet', NULL, 'ok', 0)",
    """INSERT INTO jobs VALUES (1, 1, 'Acme', 'greenhouse', 'https://acme/1', 'Intern', 'intern', 'NYC',
       'onsite', '', 'h1', 'title matches excluded pattern', '[]', 0, 1, '2026-01-01', '2026-01-01',
       '2026-01-02')""",
    """INSERT INTO jobs VALUES (2, NULL, 'Elsewhere', 'ai_discovery', 'https://e/2', 'Eng', 'eng', '',
       'remote', '', 'h2', NULL, '[]', 1, 0, '2026-01-01', '2026-01-01', NULL)""",
    """INSERT INTO providers VALUES (1, 'local', 'Mine', 'm', 0, 120, 4, '{}', 1)""",
]


async def test_migration_gives_the_owner_all_existing_data(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLERADAR_ADMIN_EMAILS", f"{OWNER_EMAIL}, other@example.com")
    get_settings.cache_clear()
    engine = db.init_engine(f"sqlite+aiosqlite:///{tmp_path}/legacy.db")
    async with engine.begin() as conn:
        await conn.run_sync(_legacy_metadata().create_all)
        for statement in LEGACY_ROWS:
            await conn.execute(text(statement))

    await db.create_all()

    async with db.sessionmaker()() as s:
        owner = await s.get(User, OWNER_ID)
        assert (owner.email, owner.is_admin) == (OWNER_EMAIL, True)
        assert (await s.get(Resume, 1)).user_id == OWNER_ID
        assert (await s.get(Provider, 1)).user_id == OWNER_ID
        subs = {sub.company_id: sub for sub in (await s.scalars(select(UserCompany))).all()}
        assert (subs[1].category, subs[1].priority, subs[1].enabled) == ("Trading", "high", True)
        assert (subs[2].category, subs[2].priority, subs[2].enabled) == ("Other", None, False)
        intern = await s.get(JobFilter, (OWNER_ID, 1))
        assert (intern.passed, intern.override, intern.reason) == (
            False,
            True,
            "title matches excluded pattern",
        )
        assert (await s.get(JobStatus, (1, 1))).notified_at is not None
        assert await s.get(JobStatus, (1, 2)) is None
        assert owner.settings["comp_baseline"] == 333000
        assert owner.settings["prefilter_target_locations"] == ["new york"]
        assert "searxng_url" not in owner.settings
        system = (await s.get(AppSetting, "app")).value
        assert system["searxng_url"] == "http://searx" and system["sync_interval_minutes"] == 60
        assert "comp_baseline" not in system
        assert owner.applicant_profile["first_name"] == "Sam"
        before = [
            await s.scalar(select(func.count()).select_from(model))
            for model in (User, UserCompany, JobFilter, JobStatus)
        ]

    async with db.sessionmaker()() as s:
        await migrate_to_multiuser(s)
    await db.create_all()

    async with db.sessionmaker()() as s:
        after = [
            await s.scalar(select(func.count()).select_from(model))
            for model in (User, UserCompany, JobFilter, JobStatus)
        ]
        assert after == before
        assert (await s.get(User, OWNER_ID)).settings["comp_baseline"] == 333000
    await engine.dispose()
    get_settings.cache_clear()


async def test_fresh_database_starts_with_the_owner_and_no_data(tmp_path, monkeypatch):
    monkeypatch.delenv("ROLERADAR_ADMIN_EMAILS", raising=False)
    get_settings.cache_clear()
    engine = db.init_engine(f"sqlite+aiosqlite:///{tmp_path}/fresh.db")
    await db.create_all()
    async with db.sessionmaker()() as s:
        users = (await s.scalars(select(User))).all()
        assert [(u.id, u.email, u.is_admin) for u in users] == [(OWNER_ID, "owner@localhost", True)]
        assert json.loads(json.dumps(users[0].settings)) == {}
        assert await s.scalar(select(func.count()).select_from(PushSubscription)) == 0
        assert await s.scalar(select(func.count()).select_from(Ranking)) == 0
    await engine.dispose()
    get_settings.cache_clear()


async def test_notification_dedupe_moved_from_jobs_to_job_status(client, monkeypatch):
    endpoints: list[str] = []
    monkeypatch.setattr(push, "webpush", lambda info, **kwargs: endpoints.append(info["endpoint"]))
    resume = await upload(client, OWNER, "CV")
    company = await follow(client, OWNER)
    job = await add_job("Great Role", company_id=company["id"])
    body = {"endpoint": "https://push.example/owner", "keys": {"p256dh": "p", "auth": "a"}}
    await client.post("/api/push/subscriptions", headers=OWNER, json=body)
    started = datetime.now(UTC)
    async with db.sessionmaker()() as s:
        s.add(
            Ranking(
                resume_id=resume["id"],
                job_id=job,
                resume_hash="r",
                job_hash="h",
                provider="local",
                model="m",
                fit_score=95,
                verdict="Strong Target",
            )
        )
        await s.commit()
        assert await push.notify_new_matches(s, OWNER_ID, started, 80) == 1
        assert await push.notify_new_matches(s, OWNER_ID, started, 80) == 0
        assert (await s.get(Job, job)).notified_at is None
    assert endpoints == ["https://push.example/owner"]


# --- security audit ---------------------------------------------------------------------------------------


async def test_a_users_board_edit_moves_only_their_subscription(client):
    board = await follow(client, OWNER)
    await follow(client, KID)

    resp = await client.patch(
        f"/api/companies/{board['id']}", headers=KID, json={"slug": "acme-eu", "category": "Mine"}
    )
    assert resp.status_code == 200, resp.text
    moved = resp.json()
    assert moved["id"] != board["id"] and (moved["slug"], moved["category"]) == ("acme-eu", "Mine")
    owner_view = (await client.get("/api/companies", headers=OWNER)).json()
    assert [(c["id"], c["slug"], c["verify_status"]) for c in owner_view] == [
        (board["id"], "acme", board["verify_status"])
    ]
    assert [c["id"] for c in (await client.get("/api/companies", headers=KID)).json()] == [moved["id"]]

    unchanged = await client.patch(
        f"/api/companies/{moved['id']}", headers=KID, json={"slug": "acme-eu", "enabled": False}
    )
    assert unchanged.json()["id"] == moved["id"] and unchanged.json()["enabled"] is False
    rename = await client.patch(f"/api/companies/{board['id']}", headers=OWNER, json={"slug": "acme-us"})
    assert rename.json()["id"] == board["id"] and rename.json()["slug"] == "acme-us"


async def test_a_user_cannot_rename_a_shared_board(client):
    board = await follow(client, OWNER)
    await follow(client, KID)
    resp = await client.patch(f"/api/companies/{board['id']}", headers=KID, json={"name": "Not Acme"})
    assert resp.status_code == 403
    assert (await client.get("/api/companies", headers=OWNER)).json()[0]["name"] == "Acme"


async def test_mcp_is_closed_behind_access_without_a_token(client):
    assert (await client.post("/mcp", json={})).status_code == 503


async def test_mcp_behind_access_with_a_token_requires_it(tmp_path, monkeypatch):
    env = {
        "ROLERADAR_ACCESS_TEAM_DOMAIN": TEAM,
        "ROLERADAR_ACCESS_AUD": AUD,
        "ROLERADAR_ADMIN_EMAILS": OWNER_EMAIL,
        "ROLERADAR_MCP_TOKEN": "mcp-secret",
    }
    async with await _app_client(tmp_path, monkeypatch, env) as c:
        assert (await c.post("/mcp", json={})).status_code == 401
    await db.dispose_engine()
    get_settings.cache_clear()


async def test_scheduled_run_hides_other_users_and_server_details_from_non_admins(client, monkeypatch):
    owner_resume, kid_resume = await upload(client, OWNER, "Owner CV"), await upload(client, KID, "Kid CV")
    async with db.sessionmaker()() as s:
        for rid in (owner_resume["id"], kid_resume["id"]):
            (await s.get(Resume, rid)).source_url = f"https://cv.example/{rid}"
        await s.commit()
    await follow(client, OWNER, name="Secret Board", slug="secret")

    async def refreshed(session, http, resume) -> bool:
        return True

    async def scraped(session, http, company) -> UpsertStats:
        return UpsertStats(inserted=3)

    monkeypatch.setattr(orchestrator, "refresh_from_source", refreshed)
    monkeypatch.setattr(orchestrator.ingest, "scrape_company", scraped)

    run = await _scheduled_run(SyncRequest(scrape=True, discover=False, rank=False))

    assert run.status == "succeeded", run.log
    kid_view = (await client.get(f"/api/sync/{run.id}", headers=KID)).json()
    kid_log = "\n".join(kid_view["log"])
    assert "Kid CV" in kid_log
    assert "Owner CV" not in kid_log and "Secret Board" not in kid_log and "Scraping" not in kid_log
    assert kid_view["stats"] == {}
    owner_view = (await client.get(f"/api/sync/{run.id}", headers=OWNER)).json()
    owner_log = "\n".join(owner_view["log"])
    assert all(text in owner_log for text in ("Owner CV", "Kid CV", "Secret Board"))
    assert owner_view["stats"]["jobs_inserted"] == 3


async def test_scheduled_run_failure_details_are_admin_only(client, monkeypatch):
    async def broken(progress) -> None:
        raise RuntimeError("disk /srv/secret is full")

    monkeypatch.setattr(orchestrator, "_refilter", broken)
    await upload(client, KID, "Kid CV")

    run = await _scheduled_run(SyncRequest(scrape=True, discover=False, rank=False))

    assert run.status == "failed"
    kid_view = (await client.get(f"/api/sync/{run.id}", headers=KID)).json()
    assert kid_view["error"] is None
    assert not any("secret" in line for line in kid_view["log"])
    owner_view = (await client.get(f"/api/sync/{run.id}", headers=OWNER)).json()
    assert "secret" in owner_view["error"]


async def test_non_admin_providers_must_point_at_public_hosts(client):
    local = {"type": "local", "name": "L", "model": "m", "base_url": "http://llm.test/v1"}
    assert (await client.post("/api/providers", headers=KID, json=local)).status_code == 403
    assert (await client.post("/api/providers/test", headers=KID, json=local)).status_code == 403
    private = {
        "type": "openai",
        "name": "O",
        "model": "m",
        "api_key": "k",
        "base_url": "http://127.0.0.1:9/v1",
    }
    for path in ("/api/providers", "/api/providers/test"):
        resp = await client.post(path, headers=KID, json=private)
        assert resp.status_code == 400, (path, resp.text)

    hosted = await client.post("/api/providers", headers=KID, json={**private, "base_url": None})
    assert hosted.status_code == 201, hosted.text
    moved = await client.patch(
        f"/api/providers/{hosted.json()['id']}",
        headers=KID,
        json={"base_url": "http://10.0.0.5/v1", "api_key": "k"},
    )
    assert moved.status_code == 400
    assert (await client.post("/api/providers", headers=OWNER, json=local)).status_code == 201


async def test_connection_test_errors_hide_response_bodies_from_non_admins(client, monkeypatch):
    from roleradar.api import providers as providers_api
    from roleradar.schemas import ConnectionTestResult

    class Raising:
        async def test_connection(self):
            raise ProviderHTTPError(500, "internal-token=abc123")

    class Failing:
        async def test_connection(self):
            return ConnectionTestResult(ok=False, message="HTTP 401: upstream says abc123")

    body = {"type": "openrouter", "name": "O", "model": "m", "api_key": "k"}
    for fake, status in ((Raising(), "500"), (Failing(), "401")):
        monkeypatch.setattr(providers_api, "build_provider", lambda config, fake=fake: fake)
        kid = (await client.post("/api/providers/test", headers=KID, json=body)).json()
        assert kid["ok"] is False and "abc123" not in kid["message"] and status in kid["message"]
        owner = (await client.post("/api/providers/test", headers=OWNER, json=body)).json()
        assert "abc123" in owner["message"]


def _discovered(url: str, title: str = "Quant Dev", description: str = LONG_DESCRIPTION) -> RawPosting:
    return RawPosting(
        source="ai_discovery",
        company_name="Acme",
        title=title,
        url=url,
        location="New York, NY",
        description=description,
    )


async def test_discovered_postings_stay_private_to_the_discoverer(client):
    await follow(client, OWNER)
    owner, kid = await user_id(client, OWNER), await user_id(client, KID)
    unattributed = await add_job("HNRole")
    async with db.sessionmaker()() as s:
        await upsert_postings(s, None, [_discovered("https://acme.example/new")], discovered_for=kid)
        found = await s.scalar(select(Job).where(Job.canonical_url == "https://acme.example/new"))
        assert (found.company_id, found.discovered_for_user_id) == (None, kid)

        changed = _discovered("https://acme.example/new", description="Changed. " + LONG_DESCRIPTION)
        await upsert_postings(s, None, [changed], discovered_for=owner)
        await s.refresh(found)
        assert found.discovered_for_user_id == kid and not found.description.startswith("Changed")

        await upsert_postings(
            s, None, [_discovered("https://acme.example/HNRole", "HNRole")], discovered_for=kid
        )
        assert (await s.get(Job, unattributed)).discovered_for_user_id is None


async def test_discovery_board_suggestions_cannot_repoint_shared_boards(client):
    board = await follow(client, OWNER)
    kid = await user_id(client, KID)
    async with db.sessionmaker()() as s:
        (await s.get(Company, board["id"])).verify_status = VerifyStatus.needs_discovery
        await s.commit()
        suggestion = {"name": "Acme", "ats_type": "lever", "slug": "acme-lever"}

        assert await orchestrator._apply_board_suggestions(s, [suggestion], kid) == 1

        shared = await s.get(Company, board["id"])
        assert (shared.ats_type, shared.slug) == ("greenhouse", "acme")
        followed = select(Company).join(UserCompany).where(UserCompany.user_id == kid)
        assert [(c.ats_type, c.slug) for c in (await s.scalars(followed)).all()] == [("lever", "acme-lever")]


async def test_discovery_reuses_a_shared_board_suggested_under_another_name(client):
    board = await follow(client, OWNER)
    kid = await user_id(client, KID)
    async with db.sessionmaker()() as s:
        suggestion = {"name": "Acme Careers", "ats_type": "greenhouse", "slug": "acme"}

        assert await orchestrator._apply_board_suggestions(s, [suggestion], kid) == 1

        boards = (await s.scalars(select(Company).where(Company.slug == "acme"))).all()
        assert [c.id for c in boards] == [board["id"]]
        assert await s.get(UserCompany, (kid, board["id"])) is not None


async def test_forced_prep_rebuild_keeps_other_users_focus(client, monkeypatch):
    from roleradar.prep import runner as prep_runner

    company = await follow(client, OWNER)
    await follow(client, KID)
    job = await add_job("Prep Role", company_id=company["id"])
    owner_resume, kid_resume = await upload(client, OWNER, "O"), await upload(client, KID, "K")
    async with db.sessionmaker()() as s:
        prep = InterviewPrep(job_id=job, status="ready")
        s.add(prep)
        await s.flush()
        for rid in (owner_resume["id"], kid_resume["id"]):
            s.add(InterviewPrepFocus(prep_id=prep.id, resume_id=rid, resume_hash="h", items=[]))
        await s.commit()

    async def no_generation(*args) -> None:
        return None

    monkeypatch.setattr(prep_runner, "_generate", no_generation)
    await prep_runner.start(job, kid_resume["id"], force=True)

    async with db.sessionmaker()() as s:
        assert list(await s.scalars(select(InterviewPrepFocus.resume_id))) == [owner_resume["id"]]


async def test_admin_rights_follow_admin_emails_on_every_login(client, monkeypatch):
    assert (await client.get("/api/me", headers=OWNER)).json()["is_admin"] is True
    monkeypatch.setenv("ROLERADAR_ADMIN_EMAILS", KID_EMAIL)
    get_settings.cache_clear()
    assert (await client.get("/api/me", headers=OWNER)).json()["is_admin"] is False
    assert (await client.get("/api/me", headers=KID)).json()["is_admin"] is True


async def test_server_refuses_to_start_without_access_when_several_users_exist(tmp_path, monkeypatch):
    from roleradar import main

    monkeypatch.setenv("ROLERADAR_DATA_DIR", str(tmp_path))
    for name in ("ROLERADAR_ACCESS_TEAM_DOMAIN", "ROLERADAR_ACCESS_AUD", "ROLERADAR_ADMIN_EMAILS"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    db.init_engine()
    await db.create_all()
    async with db.sessionmaker()() as s:
        s.add(User(email=KID_EMAIL, name="Kid"))
        await s.commit()
    await db.dispose_engine()

    app = main.create_app(frontend_dist=tmp_path / "no-dist")
    with pytest.raises(RuntimeError, match="Cloudflare Access"):
        async with main.lifespan(app):
            pass
    await db.dispose_engine()
    get_settings.cache_clear()
