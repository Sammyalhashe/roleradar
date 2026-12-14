import hashlib
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from roleradar import db
from roleradar.ai.providers.base import LLMProvider, ProviderConfig
from roleradar.config import get_settings
from roleradar.models import Company, Job, Resume, SyncRun
from roleradar.schemas import AppSettingsOut, SyncRunOut
from roleradar.sync import orchestrator

LONG_DESCRIPTION = "Build low-latency trading systems in C++ and own them end to end. " * 5


class RecordingProvider(LLMProvider):
    def __init__(self):
        super().__init__(ProviderConfig(type="local", model="m", concurrency=1))
        self.ranked: list[tuple[str, str]] = []

    async def test_connection(self):
        raise NotImplementedError

    async def run_agent(self, system, user, tools, max_steps=8):
        raise NotImplementedError

    async def complete_json(self, system, user, json_schema):
        label = next(line for line in user.splitlines() if line.startswith("## Resume:"))
        title = next(line for line in user.splitlines() if line.startswith("Title:"))
        self.ranked.append((label.removeprefix('## Resume: "').rstrip('"'), title.removeprefix("Title: ")))
        return {
            "fit_score": 70,
            "verdict": "Worth Applying",
            "comp_reality_check": "ok",
            "comp_viability": 0.9,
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


@pytest.fixture
async def client(engine, tmp_path):
    from roleradar.main import create_app

    app = create_app(frontend_dist=tmp_path / "none")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def add_resume(label: str) -> Resume:
    async with db.sessionmaker()() as s:
        resume = Resume(
            label=label,
            filename="r.md",
            file_type="md",
            file_path="/dev/null",
            extracted_text=f"text {label}",
            content_hash=hashlib.sha256(label.encode()).hexdigest(),
            standing_context="NYC",
        )
        s.add(resume)
        await s.commit()
        return resume


async def add_company(name: str, category: str, ats_type: str = "greenhouse") -> Company:
    async with db.sessionmaker()() as s:
        company = Company(name=name, category=category, ats_type=ats_type, slug=name.lower())
        s.add(company)
        await s.commit()
        return company


async def add_job(
    title: str,
    company: Company | None = None,
    description: str = LONG_DESCRIPTION,
    age_minutes: int = 0,
    company_name: str = "Acme",
) -> Job:
    async with db.sessionmaker()() as s:
        job = Job(
            company_id=company.id if company else None,
            company_name=company.name if company else company_name,
            source="hn" if company is None else "greenhouse",
            canonical_url=f"https://x/{title}",
            title=title,
            normalized_title=title.lower(),
            location="NYC",
            description=description,
            content_hash=title,
            first_seen_at=datetime.now(UTC) - timedelta(minutes=age_minutes),
        )
        s.add(job)
        await s.commit()
        return job


async def test_resumes_phase_serializes_and_status_endpoint_stays_up(client):
    async with db.sessionmaker()() as s:
        run = SyncRun(options={}, status="running", phase="resumes", stats={}, log=[])
        s.add(run)
        await s.commit()
        assert SyncRunOut.model_validate(run).phase == "resumes"

    response = await client.get("/api/status")

    assert response.status_code == 200
    assert response.json()["current_sync"]["phase"] == "resumes"


async def test_watchlist_ranks_before_discovered_before_aggregator(engine):
    resume = await add_resume("A")
    watchlist = await add_company("Jane Street", "Trading")
    discovered = await add_company("Newco", "AI Discovered")
    # Newest-first ordering alone would pick the HN and discovered jobs.
    await add_job("watchlist", watchlist, age_minutes=30)
    await add_job("discovered", discovered, age_minutes=10)
    await add_job("hn", None, age_minutes=0)

    async with db.sessionmaker()() as s:
        picked = await orchestrator._jobs_needing_rank(s, resume, "local", "m", 250_000, 2)

    assert [j.title for j in picked] == ["watchlist", "discovered"]


async def test_aggregator_company_rows_count_as_aggregator_tier(engine):
    resume = await add_resume("A")
    builtin = await add_company("BuiltInNYC", "Boards", ats_type="builtin")
    watchlist = await add_company("HRT", "Trading")
    await add_job("builtin", builtin, age_minutes=0)
    await add_job("watchlist", watchlist, age_minutes=60)

    async with db.sessionmaker()() as s:
        picked = await orchestrator._jobs_needing_rank(s, resume, "local", "m", 250_000, 2)

    assert [j.title for j in picked] == ["watchlist", "builtin"]


async def test_jobs_without_description_are_never_sent_to_the_provider(engine):
    resume = await add_resume("A")
    await add_job("empty", description="")
    await add_job("tags only", description="<p> </p><br>")
    await add_job("real")
    provider = RecordingProvider()
    progress = await _progress()

    await orchestrator._rank(progress, provider, "local", "m", [resume], AppSettingsOut())

    assert [title for _, title in provider.ranked] == ["real"]
    log = await _log(progress)
    assert "Skipped 2 jobs with no description" in log
    assert (
        f'rank selection resume={resume.id} "A": 3 eligible, 0 already ranked, 2 skipped (no description)'
        in log
    )
    assert "1 selected (tier0=0 tier1=0 tier2=1) provider=local model=m" in log


async def test_rank_round_robins_across_resumes(engine):
    a, b = await add_resume("A"), await add_resume("B")
    for n in range(30):
        await add_job(f"job {n:02}", age_minutes=n)
    provider = RecordingProvider()

    await orchestrator._rank(await _progress(), provider, "local", "m", [a, b], AppSettingsOut())

    assert len(provider.ranked) == 60
    first_b = provider.ranked.index(("B", "job 00"))
    twenty_sixth_a = provider.ranked.index(("A", "job 25"))
    assert first_b < twenty_sixth_a


async def _progress():
    async with db.sessionmaker()() as s:
        run = SyncRun(options={}, status="running", phase="queued", stats={}, log=[])
        s.add(run)
        await s.commit()
    return orchestrator._Progress(run.id)


async def _log(progress) -> str:
    async with db.sessionmaker()() as s:
        run = await s.get(SyncRun, progress.run_id)
    return " ".join(entry["message"] if isinstance(entry, dict) else str(entry) for entry in run.log)


def test_configure_logging_is_idempotent_and_honours_level(monkeypatch):
    import logging

    from roleradar.main import configure_logging

    logger = logging.getLogger("roleradar")
    monkeypatch.setattr(logger, "handlers", [])
    monkeypatch.setattr(logger, "level", logger.level)
    monkeypatch.setattr(logger, "propagate", logger.propagate)
    monkeypatch.setenv("ROLERADAR_LOG_LEVEL", "warning")
    get_settings.cache_clear()
    try:
        configure_logging()
        configure_logging()
        assert len(logger.handlers) == 1
        assert logger.level == logging.WARNING
        assert not logger.propagate
        assert logger.handlers[0].formatter._fmt == "%(levelname)s %(name)s: %(message)s"
    finally:
        get_settings.cache_clear()


async def test_phase_transitions_and_run_end_are_logged(engine, caplog):
    progress = await _progress()

    with caplog.at_level("INFO", logger="roleradar"):
        await progress.update("scraping", phase="scraping")
        await progress.update("still scraping", phase="scraping")
        await progress.update("ranking", phase="ranking")

    transitions = [r.getMessage() for r in caplog.records if " phase " in r.getMessage()]
    assert len(transitions) == 2
    assert "phase queued -> scraping after" in transitions[0]
    assert "phase scraping -> ranking after" in transitions[1]


async def test_selection_interleaves_companies_within_a_tier(engine):
    resume = await add_resume("A")
    a, b, c = [await add_company(name, "Trading") for name in ("Aaa", "Bbb", "Ccc")]
    for title, company, age in [
        ("A3", a, 30),
        ("A2", a, 20),
        ("A1", a, 10),
        ("B1", b, 40),
        ("C2", c, 50),
        ("C1", c, 45),
    ]:
        await add_job(title, company, age_minutes=age)

    async with db.sessionmaker()() as s:
        picked = await orchestrator._jobs_needing_rank(s, resume, "local", "m", 250_000, 4)

    assert [j.title for j in picked] == ["A1", "B1", "C1", "A2"]


async def test_interleaving_keeps_tier_order_and_groups_aggregator_jobs_by_name(engine):
    resume = await add_resume("A")
    watchlist = await add_company("Zed", "Trading")
    await add_job("hn-x1", None, company_name="X", age_minutes=0)
    await add_job("hn-x2", None, company_name="X", age_minutes=1)
    await add_job("hn-y1", None, company_name="Y", age_minutes=2)
    await add_job("zed", watchlist, age_minutes=99)

    async with db.sessionmaker()() as s:
        picked = await orchestrator._jobs_needing_rank(s, resume, "local", "m", 250_000, 10)

    assert [j.title for j in picked] == ["zed", "hn-x1", "hn-y1", "hn-x2"]
