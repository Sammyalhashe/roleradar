import asyncio
import hashlib

import httpx
import pytest

from roleradar import db, ranking
from roleradar.ai.providers import ProviderConfig
from roleradar.config import get_settings
from roleradar.models import Job, Resume, SyncRun, Verdict
from roleradar.schemas import SyncRequest
from roleradar.sync import orchestrator


class CountingProvider:
    def __init__(self):
        self.config = ProviderConfig(type="local", model="m")
        self.calls = 0

    async def complete_json(self, system, user, schema):
        self.calls += 1
        return {
            "fit_score": 70,
            "verdict": "Worth Applying",
            "comp_reality_check": "ok",
            "why_it_fits_this_resume": "fits",
            "buzzword_decode": [],
            "missing_or_watchouts": [],
        }


@pytest.fixture
async def engine(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLERADAR_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    db.init_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    await db.create_all()
    yield
    await db.dispose_engine()
    get_settings.cache_clear()


async def _resume(label: str, text: str, context: str) -> Resume:
    async with db.sessionmaker()() as s:
        r = Resume(
            label=label,
            filename="r.md",
            file_type="md",
            file_path="/dev/null",
            extracted_text=text,
            content_hash=hashlib.sha256(text.encode()).hexdigest(),
            standing_context=context,
        )
        s.add(r)
        await s.commit()
        return r


async def _job(url: str, title: str = "Systems Engineer", location: str = "NYC") -> Job:
    async with db.sessionmaker()() as s:
        j = Job(
            company_name="Acme",
            source="greenhouse",
            canonical_url=url,
            title=title,
            normalized_title=title.lower(),
            location=location,
            description="same " * 50,
            content_hash="h",
        )
        s.add(j)
        await s.commit()
        return j


async def test_same_text_different_context_both_need_ranking(engine):
    a = await _resume("A", "identical text", "context A")
    b = await _resume("B", "identical text", "context B")
    job = await _job("https://x/1")
    provider = CountingProvider()
    async with db.sessionmaker()() as s:
        await ranking.rank_job(s, provider, a, job, 250_000)
        pending_b = await orchestrator._jobs_needing_rank(s, b, "local", "m", 250_000, 10)
        pending_a = await orchestrator._jobs_needing_rank(s, a, "local", "m", 250_000, 10)
    assert [j.id for j in pending_b] == [job.id]
    assert pending_a == []


async def test_context_edit_invalidates_cached_ranking(engine):
    r = await _resume("A", "text", "old context")
    job = await _job("https://x/1")
    provider = CountingProvider()
    async with db.sessionmaker()() as s:
        await ranking.rank_job(s, provider, r, job, 250_000)
        r = await s.get(Resume, r.id)
        r.standing_context = "new context"
        await s.commit()
        await ranking.rank_job(s, provider, r, job, 250_000)
    assert provider.calls == 2


async def test_identical_job_content_ranked_separately(engine):
    r = await _resume("A", "text", "ctx")
    j1, j2 = await _job("https://x/1", location="NYC"), await _job("https://x/2", location="Remote")
    provider = CountingProvider()
    async with db.sessionmaker()() as s:
        first = await ranking.rank_job(s, provider, r, j1, 250_000)
        second = await ranking.rank_job(s, provider, r, j2, 250_000, force=True)
        assert (first.job_id, second.job_id) == (j1.id, j2.id)
        assert first.id != second.id


@pytest.mark.parametrize(
    ("text", "score", "expected"),
    [
        ("Skip - not a strong fit", 20, Verdict.skip),
        ("Not worth applying", 20, Verdict.skip),
        ("Passionate fit", 85, Verdict.strong_target),
        ("Strong Target", 30, Verdict.strong_target),
        ("stretch / pivot", 50, Verdict.stretch),
    ],
)
def test_verdict_coercion_does_not_invert(text, score, expected):
    assert ranking._coerce_verdict(text, score) == expected


async def test_concurrent_progress_updates_are_not_lost(engine):
    async with db.sessionmaker()() as s:
        run = SyncRun(options={}, stats={}, log=[])
        s.add(run)
        await s.commit()
    progress = orchestrator._Progress(run.id)
    await asyncio.gather(
        *(progress.bump_stats(ranked=1) for _ in range(20)), *(progress.update(f"msg {i}") for i in range(20))
    )
    async with db.sessionmaker()() as s:
        stored = await s.get(SyncRun, run.id)
    assert stored.stats == {"ranked": 20}
    assert len(stored.log) == 20


async def test_concurrent_starts_create_one_run(engine, monkeypatch):
    release = asyncio.Event()

    async def fake_run(run_id, request):
        await release.wait()

    monkeypatch.setattr(orchestrator, "_run", fake_run)
    monkeypatch.setattr(orchestrator, "_current", None)
    results = await asyncio.gather(
        orchestrator.start(SyncRequest()), orchestrator.start(SyncRequest()), return_exceptions=True
    )
    release.set()
    assert sum(isinstance(r, SyncRun) for r in results) == 1
    assert sum(isinstance(r, orchestrator.SyncAlreadyRunning) for r in results) == 1


@pytest.fixture
async def client(engine, tmp_path):
    from roleradar.main import create_app

    app = create_app(frontend_dist=tmp_path / "none")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_moving_base_url_requires_key(client):
    created = (
        await client.post(
            "/api/providers",
            json={
                "type": "openrouter",
                "name": "OR",
                "model": "m",
                "api_key": "sk-secret-123456789",
            },
        )
    ).json()
    moved = await client.patch(f"/api/providers/{created['id']}", json={"base_url": "http://attacker"})
    assert moved.status_code == 400
    with_key = await client.patch(
        f"/api/providers/{created['id']}",
        json={"base_url": "http://other", "api_key": "sk-new-key-987654321"},
    )
    assert with_key.status_code == 200


async def test_unlisted_host_rejected(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ROLERADAR_ALLOWED_HOSTS", "roleradar.example,localhost")
    get_settings.cache_clear()
    from roleradar.main import create_app

    app = create_app(frontend_dist=tmp_path / "none")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://evil.example") as c:
        assert (await c.get("/api/health")).status_code == 400
    async with httpx.AsyncClient(transport=transport, base_url="http://roleradar.example") as c:
        assert (await c.get("/api/health")).status_code == 200


async def test_watchlist_seeded_only_once(engine):
    from sqlalchemy import delete, func, select

    from roleradar.models import Company

    await orchestrator.on_startup()
    async with db.sessionmaker()() as s:
        await s.execute(delete(Company).where(Company.name == "Jane Street"))
        await s.commit()
    await orchestrator.on_startup()
    async with db.sessionmaker()() as s:
        assert (
            await s.scalar(select(func.count()).select_from(Company).where(Company.name == "Jane Street"))
            == 0
        )


async def test_stale_count_clears_after_rerank(client):
    resume = (
        await client.post(
            "/api/resumes", data={"label": "A"}, files={"file": ("a.md", b"original text", "text/markdown")}
        )
    ).json()
    job = await _job("https://x/stale")
    provider = CountingProvider()
    async with db.sessionmaker()() as s:
        await ranking.rank_job(s, provider, await s.get(Resume, resume["id"]), job, 200_000)
    await client.put(
        f"/api/resumes/{resume['id']}/file", files={"file": ("b.md", b"new text", "text/markdown")}
    )
    assert (await client.get(f"/api/resumes/{resume['id']}")).json()["stale_ranking_count"] == 1
    async with db.sessionmaker()() as s:
        await ranking.rank_job(s, provider, await s.get(Resume, resume["id"]), job, 200_000)
    assert (await client.get(f"/api/resumes/{resume['id']}")).json()["stale_ranking_count"] == 0


async def test_upsert_survives_concurrent_writer(engine):
    from roleradar import ingest
    from roleradar.models import Company
    from roleradar.schemas import AppSettingsOut
    from roleradar.scrapers.base import RawPosting

    async with db.sessionmaker()() as s:
        company = Company(name="Acme", category="x", ats_type="greenhouse", slug="acme")
        run = SyncRun(options={}, stats={}, log=[])
        s.add_all([company, run])
        await s.commit()
    stop = asyncio.Event()

    async def hammer() -> None:
        while not stop.is_set():
            async with db.sessionmaker()() as s:
                (await s.get(SyncRun, run.id)).progress_done += 1
                await s.commit()
            await asyncio.sleep(0)

    writer = asyncio.create_task(hammer())
    postings = [
        RawPosting(source="greenhouse", company_name="Acme", title=f"Engineer {i}", url=f"https://x/{i}")
        for i in range(40)
    ]
    async with db.sessionmaker()() as s:
        stats = await ingest.upsert_postings(s, await s.get(Company, company.id), postings, AppSettingsOut())
    stop.set()
    await writer
    assert (stats.inserted, stats.errors) == (40, 0)
