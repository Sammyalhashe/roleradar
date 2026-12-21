import hashlib

import httpx
import pytest
from sqlalchemy import select

from roleradar import db
from roleradar.config import get_settings
from roleradar.models import OWNER_ID, Job, JobFilter, Provider, Ranking, UserCompany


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


async def _upload(client, label: str, body: str) -> dict:
    resp = await client.post(
        "/api/resumes",
        data={"label": label, "track_tags": '["c++", "low-latency"]'},
        files={"file": (f"{label}.md", body.encode(), "text/markdown")},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _add_job(title: str, company: str, *, passed: bool = True) -> int:
    async with db.sessionmaker()() as s:
        job = Job(
            company_name=company,
            source="greenhouse",
            canonical_url=f"https://x/{company}/{title}",
            title=title,
            normalized_title=title.lower(),
            location="New York, NY",
            work_mode="hybrid",
            description=f"{title} at {company}",
            content_hash=hashlib.sha256(title.encode()).hexdigest(),
        )
        s.add(job)
        await s.flush()
        s.add(JobFilter(user_id=OWNER_ID, job_id=job.id, passed=passed))
        await s.commit()
        return job.id


async def _add_ranking(
    resume: dict, job_id: int, score: int, why: str, verdict: str = "Worth Applying"
) -> None:
    async with db.sessionmaker()() as s:
        job = await s.get(Job, job_id)
        s.add(
            Ranking(
                resume_id=resume["id"],
                job_id=job_id,
                resume_hash=resume["content_hash"],
                job_hash=job.content_hash,
                provider="openai",
                model="m",
                fit_score=score,
                verdict=verdict,
                comp_reality_check="ok",
                why_it_fits_this_resume=why,
                buzzword_decode=[],
                missing_or_watchouts=[],
            )
        )
        await s.commit()


async def test_health(client):
    resp = await client.get("/api/health")
    assert resp.status_code == 200 and resp.json()["status"] == "ok"


async def test_upload_defaults_and_reorder(client):
    a = await _upload(client, "Low-Latency Trading", "# A\nC++20/23 lock-free std::jthread")
    b = await _upload(client, "Crypto Infra", "# B\nRust Solana validator")
    assert a["standing_context"].startswith("Senior software engineer")
    assert a["track_tags"] == ["c++", "low-latency"]

    resp = await client.post("/api/resumes/reorder", json={"resume_ids": [b["id"], a["id"]]})
    assert [r["label"] for r in resp.json()] == ["Crypto Infra", "Low-Latency Trading"]


async def test_unsupported_resume_type_rejected(client):
    resp = await client.post("/api/resumes", data={"label": "x"}, files={"file": ("cv.docx", b"x")})
    assert resp.status_code == 415


async def test_rankings_and_status_isolated_per_resume(client):
    a = await _upload(client, "Low-Latency Trading", "C++ market data feed handlers")
    b = await _upload(client, "Crypto Infra", "Rust Solana validator client")
    hft, chain = (
        await _add_job("Low Latency C++ Engineer", "HRT"),
        await _add_job("Validator Engineer", "Anza"),
    )
    for resume, job, score, why in [
        (a, hft, 92, "feed handlers"),
        (a, chain, 40, "weak"),
        (b, hft, 35, "no rust"),
        (b, chain, 88, "solana"),
    ]:
        await _add_ranking(resume, job, score, why)

    rows_a = (await client.get(f"/api/resumes/{a['id']}/jobs")).json()["items"]
    rows_b = (await client.get(f"/api/resumes/{b['id']}/jobs")).json()["items"]
    assert [r["id"] for r in rows_a] == [hft, chain]
    assert [r["id"] for r in rows_b] == [chain, hft]
    assert rows_a[0]["ranking"]["why_it_fits_this_resume"] == "feed handlers"
    assert rows_b[0]["ranking"]["why_it_fits_this_resume"] == "solana"

    await client.put(f"/api/resumes/{a['id']}/jobs/{hft}/status", json={"status": "saved"})
    saved_a = (await client.get(f"/api/resumes/{a['id']}/jobs", params={"status": "saved"})).json()
    saved_b = (await client.get(f"/api/resumes/{b['id']}/jobs", params={"status": "saved"})).json()
    assert [r["id"] for r in saved_a["items"]] == [hft]
    assert saved_b["total"] == 0

    cmp = (await client.get(f"/api/jobs/{hft}/compare", params={"a": a["id"], "b": b["id"]})).json()
    assert (cmp["a"]["ranking"]["fit_score"], cmp["b"]["ranking"]["fit_score"]) == (92, 35)


async def test_replacing_resume_file_marks_rankings_stale(client):
    a = await _upload(client, "Trading", "original resume text")
    job = await _add_job("Systems Engineer", "Jump")
    await _add_ranking(a, job, 70, "x")

    resp = await client.put(
        f"/api/resumes/{a['id']}/file", files={"file": ("v2.txt", b"rewritten resume text", "text/plain")}
    )
    assert resp.json()["stale_ranking_count"] == 1
    row = (await client.get(f"/api/resumes/{a['id']}/jobs")).json()["items"][0]
    assert row["ranking_stale"] is True


async def test_stale_count_skips_jobs_ranking_will_never_revisit(client):
    a = await _upload(client, "Trading", "resume text")
    rerankable = await _add_job("Systems Engineer", "Jump")
    excluded = await _add_job("Office Manager", "Jump", passed=False)
    dismissed = await _add_job("Sales Engineer", "Jump")
    for job in (rerankable, excluded, dismissed):
        await _add_ranking(a, job, 70, "x")
    await client.put(f"/api/resumes/{a['id']}/jobs/{dismissed}/status", json={"status": "dismissed"})

    assert (await client.get(f"/api/resumes/{a['id']}")).json()["stale_ranking_count"] == 1


async def test_provider_key_masked_and_never_returned(client, monkeypatch):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("ROLERADAR_SECRET_KEY", Fernet.generate_key().decode())
    get_settings.cache_clear()
    secret = "sk-test-1234567890abcdef"
    resp = await client.post(
        "/api/providers",
        json={
            "type": "openai",
            "name": "OpenAI",
            "model": "gpt-x",
            "api_key": secret,
        },
    )
    assert resp.status_code == 201, resp.text
    listing = (await client.get("/api/providers")).text
    assert secret not in listing and "cdef" in listing
    assert (await client.get("/api/status")).json()["ai_configured"] is True
    async with db.sessionmaker()() as s:
        stored = (await s.execute(select(Provider))).scalars().one().api_key_enc
    assert stored.startswith("fernet:") and secret not in stored


async def test_location_scope_filter(client):
    a = await _upload(client, "Trading", "C++")
    nyc, chi = await _add_job("Systems Engineer", "HRT"), await _add_job("Systems Engineer", "Citadel")
    async with db.sessionmaker()() as s:
        (await s.get(Job, chi)).location = "Chicago, IL"
        (await s.get(Job, chi)).work_mode = "onsite"
        await s.commit()
    remote = await _add_job("Platform Engineer", "Modal")
    async with db.sessionmaker()() as s:
        (await s.get(Job, remote)).location, (await s.get(Job, remote)).work_mode = "United States", "remote"
        await s.commit()

    async def ids(scope: str) -> set[int]:
        resp = await client.get(f"/api/resumes/{a['id']}/jobs", params={"location_scope": scope})
        return {r["id"] for r in resp.json()["items"]}

    assert await ids("nyc_or_remote") == {nyc, remote}
    assert await ids("nyc") == {nyc}
    assert await ids("remote") == {remote}
    assert await ids("any") == {nyc, chi, remote}


async def _view_fixture(client) -> tuple[dict, dict[str, int]]:
    resume = await _upload(client, "Trading", "C++ market data")
    ids = {
        title: await _add_job(title, "HRT", passed=title != "Filtered")
        for title in ["Match", "Skipped", "Dismissed", "Unranked", "Filtered"]
    }
    await _add_ranking(resume, ids["Match"], 90, "fits")
    await _add_ranking(resume, ids["Skipped"], 20, "meh", verdict="Skip")
    await _add_ranking(resume, ids["Dismissed"], 80, "fits", verdict="Strong Target")
    await _add_ranking(resume, ids["Filtered"], 70, "fits")
    status_url = f"/api/resumes/{resume['id']}/jobs/{ids['Dismissed']}/status"
    await client.put(status_url, json={"status": "dismissed"})
    return resume, ids


async def test_matches_only_keeps_ranked_non_skip_jobs(client):
    resume, ids = await _view_fixture(client)
    body = (await client.get(f"/api/resumes/{resume['id']}/jobs", params={"matches_only": True})).json()
    assert [r["id"] for r in body["items"]] == [ids["Match"]]
    assert body["total"] == 1


async def test_pool_and_ranked_counts_ignore_view_filters(client):
    resume, _ = await _view_fixture(client)
    url = f"/api/resumes/{resume['id']}/jobs"
    for params in [{}, {"matches_only": True}, {"min_score": 95}, {"q": "nomatch"}]:
        body = (await client.get(url, params=params)).json()
        assert (body["pool"], body["ranked"]) == (3, 2), params


async def test_dismissed_jobs_are_hidden_unless_status_asks_for_them(client):
    resume, ids = await _view_fixture(client)
    url = f"/api/resumes/{resume['id']}/jobs"
    default = {r["id"] for r in (await client.get(url)).json()["items"]}
    assert ids["Dismissed"] not in default and ids["Match"] in default
    shown = (await client.get(url, params={"status": "dismissed"})).json()["items"]
    assert [r["id"] for r in shown] == [ids["Dismissed"]]


async def test_company_priority_round_trips_with_normal_stored_as_null(client):
    created = (
        await client.post(
            "/api/companies",
            json={
                "name": "HRT",
                "category": "Trading",
                "ats_type": "greenhouse",
                "slug": "hrt",
                "priority": "high",
            },
        )
    ).json()
    assert created["priority"] == "high"
    assert (await client.get("/api/companies")).json()[0]["priority"] == "high"

    updated = (await client.patch(f"/api/companies/{created['id']}", json={"priority": "low"})).json()
    assert updated["priority"] == "low"
    reset = (await client.patch(f"/api/companies/{created['id']}", json={"priority": "normal"})).json()
    assert reset["priority"] == "normal"
    async with db.sessionmaker()() as s:
        assert (await s.get(UserCompany, (OWNER_ID, created["id"]))).priority is None

    untouched = (await client.patch(f"/api/companies/{created['id']}", json={"enabled": False})).json()
    assert untouched["priority"] == "normal"
    default = (
        await client.post("/api/companies", json={"name": "X", "category": "T", "ats_type": "custom"})
    ).json()
    assert default["priority"] == "normal"
