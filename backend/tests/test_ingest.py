import json
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
import respx
from sqlalchemy import select

from roleradar import ingest
from roleradar.ai import tools
from roleradar.ingest.normalize import canonical_url, normalize_title, parse_salary
from roleradar.ingest.seed import BOARDS, SEED_ENTRIES
from roleradar.models import OWNER_ID, Company, Job, JobFilter, UserCompany, VerifyStatus
from roleradar.schemas import AppSettingsOut
from roleradar.scrapers.base import RawPosting

ATS = Path(__file__).parent / "fixtures" / "ats"


def raw(**overrides) -> RawPosting:
    fields = {
        "source": "greenhouse",
        "company_name": "Acme",
        "title": "Senior C++ Engineer",
        "url": "https://boards.greenhouse.io/acme/jobs/1",
        "location": "New York, NY",
        "description": "Build things.",
    }
    return RawPosting(**(fields | overrides))


@pytest.fixture
def settings() -> AppSettingsOut:
    return AppSettingsOut()


@pytest.mark.parametrize(
    ("text", "low", "high"),
    [
        ("Pay: $200,000 - $250,000 per year", 200000, 250000),
        ("$200K–$300K + equity", 200000, 300000),
        ("USD 180k-220k", 180000, 220000),
        ("$200-300K", 200000, 300000),
        ("$80 - $100 per hour", None, None),
        ("$80/hr - $100/hr", None, None),
        ("no pay info", None, None),
        ("The estimated base salary range is 200,000 to 250,000 USD per year", 200000, 250000),
        ("anticipated to be between $150,000 and $300,000, which is based on", 150000, 300000),
        ("The annual base salary range for this position is $175,000 $225,000 depending on", 175000, 225000),
        ("The Base Salary for this role is $250,000. This range is representative", 250000, 250000),
        ("an anticipated base salary of $200,000 USD in New York or £150,000 GBP in London", 200000, 200000),
        ("More than 20,000 organizations worldwide use it", None, None),
        ("We raised $300,000,000 from investors", None, None),
        ("401k retirement plan + $1,000 home office stipend", None, None),
    ],
)
def test_parse_salary(text, low, high):
    _, got_low, got_high = parse_salary(text)
    assert (got_low, got_high) == (low, high)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Compensation\n\nBase: $175,000—$225,000 USD\n\nAbout Us\n\nIMC is a r", "$175,000—$225,000"),
        ("The range is 200,000 to 250,000 USD per year (or local equivalent).", "200,000 to 250,000 USD"),
        ("The Base Salary is $250,000. This range is representative", "salary is $250,000"),
    ],
)
def test_parse_salary_text_stops_at_the_amount(text, expected):
    got, _, _ = parse_salary(text)
    assert got is not None and got.lower() == expected.lower()


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Senior C++ Engineer (R12345)", "senior c++ engineer"),
        ("  Staff   Software-Engineer,  Infra!! ", "staff software engineer infra"),
        ("Rust Developer [REQ-20931]", "rust developer"),
        ("SRE - R-98765", "sre"),
    ],
)
def test_normalize_title(title, expected):
    assert normalize_title(title) == expected


def test_canonical_url_strips_tracking():
    url = "https://Boards.Greenhouse.io/acme/jobs/1/?gh_src=x&utm_source=li&gh_jid=1&lever-source=y#apply"
    assert canonical_url(url) == "https://boards.greenhouse.io/acme/jobs/1?gh_jid=1"


def test_normalize_html_description_and_tech():
    data = json.loads((ATS / "greenhouse_jobs.json").read_text())["jobs"][0]
    import html

    posting = raw(
        title=data["title"],
        description=html.unescape(data["content"]),
        description_is_html=True,
        salary_text=None,
        location="New York, NY",
    )
    job = ingest.normalize(posting)
    assert "<" not in job.description
    assert "- Rust and Python tooling" in job.description
    assert {"C++20", "Rust", "Python", "DPDK"} <= set(job.tech_keywords)
    assert (job.salary_min, job.salary_max) == (200000, 250000)
    assert job.work_mode == "hybrid"
    assert job.normalized_title == "senior c++ engineer low latency"
    assert len(job.content_hash) == 64


@pytest.mark.parametrize(
    ("workplace", "location", "description", "expected"),
    [
        ("Remote", "NYC", "", "remote"),
        ("hybrid", "NYC", "", "hybrid"),
        ("OnSite", "NYC", "", "onsite"),
        (None, "Remote - US", "", "remote"),
        (None, "NYC", "We are a remote-first company", "remote"),
        (None, "NYC", "Three days in office, hybrid schedule", "hybrid"),
        (None, "NYC", "Nothing here", "unknown"),
    ],
)
def test_work_mode(workplace, location, description, expected):
    assert (
        ingest.normalize(raw(workplace_type=workplace, location=location, description=description)).work_mode
        == expected
    )


def test_go_detection_is_conservative():
    assert "Go" in ingest.normalize(raw(description="Experience with C++, Go, Rust")).tech_keywords
    assert "Go" not in ingest.normalize(raw(description="Go beyond expectations")).tech_keywords


def posting(title: str, location: str = "New York, NY", **overrides):
    return ingest.normalize(raw(title=title, location=location, **overrides))


def test_prefilter(settings):
    assert ingest.apply_prefilter(posting("Senior C++ Engineer"), settings) == (True, None)
    passed, reason = ingest.apply_prefilter(posting("Software Engineering Intern"), settings)
    assert not passed and "excluded" in reason
    passed, reason = ingest.apply_prefilter(posting("Office Manager"), settings)
    assert not passed and "engineering" in reason
    relaxed = settings.model_copy(update={"prefilter_require_engineering": False})
    assert ingest.apply_prefilter(posting("Office Manager"), relaxed)[0]
    disabled = settings.model_copy(update={"prefilter_enabled": False})
    assert ingest.apply_prefilter(posting("Sales Intern"), disabled)[0]


@pytest.fixture
def nyc_only(settings) -> AppSettingsOut:
    return settings.model_copy(update={"prefilter_target_locations": ["new york", "toronto"]})


@pytest.mark.parametrize(
    ("location", "overrides", "passes"),
    [
        ("New York, NY", {}, True),
        ("TORONTO, ON", {}, True),
        ("London, New York City", {}, True),
        ("London, UK", {"workplace_type": "Remote"}, True),
        ("", {}, True),
        ("London, UK", {}, False),
        ("Singapore", {}, False),
        ("United States", {}, True),
        ("North America", {}, True),
        ("USA", {}, True),
        ("Canada", {}, True),
        ("US / Canada", {}, True),
        ("San Francisco, CA, United States", {}, False),
        ("United Kingdom", {}, False),
    ],
)
def test_prefilter_target_locations(nyc_only, location, overrides, passes):
    passed, reason = ingest.apply_prefilter(posting("Senior C++ Engineer", location, **overrides), nyc_only)
    assert passed is passes
    assert (reason is None) == passes
    if not passes:
        assert reason == f'location "{location}" is outside target locations'


def test_prefilter_without_target_locations_ignores_location(settings):
    assert settings.prefilter_target_locations == []
    assert ingest.apply_prefilter(posting("Senior C++ Engineer", "Singapore"), settings) == (True, None)


async def make_company(session, name="Acme", slug="acme", ats="greenhouse", enabled=True) -> Company:
    company = Company(name=name, category="Test", ats_type=ats, slug=slug)
    session.add(company)
    await session.flush()
    session.add(UserCompany(user_id=OWNER_ID, company_id=company.id, category="Test", enabled=enabled))
    await session.commit()
    return company


async def test_upsert_insert_unchanged_update(db_session):
    company = await make_company(db_session)
    first = await ingest.upsert_postings(db_session, company, [raw()])
    assert (first.inserted, first.updated, first.unchanged) == (1, 0, 0)
    job = (await db_session.scalars(select(Job))).one()
    first_seen = job.first_seen_at
    assert job.company_id == company.id and first.changed_job_ids == [job.id]

    again = await ingest.upsert_postings(db_session, company, [raw()])
    assert (again.inserted, again.updated, again.unchanged) == (0, 0, 1)
    assert again.changed_job_ids == []

    changed = await ingest.upsert_postings(
        db_session, company, [raw(description="New text $200,000 - $250,000")]
    )
    assert (changed.updated, changed.changed_job_ids) == (1, [job.id])
    await db_session.refresh(job)
    assert job.description.startswith("New text")
    assert job.salary_min == 200000
    assert job.first_seen_at == first_seen and job.last_seen_at >= first_seen
    assert isinstance(job.first_seen_at, datetime)


async def test_dedupe_by_canonical_url_then_identity(db_session):
    company = await make_company(db_session)
    await ingest.upsert_postings(db_session, company, [raw()])

    same_url = raw(
        url="https://boards.greenhouse.io/acme/jobs/1?utm_source=x", title="Senior C++ Engineer II"
    )
    stats = await ingest.upsert_postings(db_session, company, [same_url])
    assert stats.inserted == 0 and stats.updated == 1

    same_identity = raw(url="https://careers.acme.com/job/99", title="Senior C++ Engineer II (R555)")
    stats = await ingest.upsert_postings(db_session, company, [same_identity])
    assert stats.inserted == 0
    assert len((await db_session.scalars(select(Job))).all()) == 1

    other_location = raw(url="https://careers.acme.com/job/100", location="London")
    assert (await ingest.upsert_postings(db_session, company, [other_location])).inserted == 1


async def test_prefilter_excludes_but_preserves_override(db_session):
    company = await make_company(db_session)
    intern = raw(title="Software Engineer Intern", url="https://x.example/job/1")
    stats = await ingest.upsert_postings(db_session, company, [intern])
    assert (stats.inserted, stats.excluded, stats.changed_job_ids) == (1, 1, [])
    job = (await db_session.scalars(select(Job))).one()
    verdict = await db_session.get(JobFilter, (OWNER_ID, job.id))
    assert verdict.passed is False and verdict.reason

    verdict.override = True
    await db_session.commit()
    stats = await ingest.upsert_postings(
        db_session, company, [raw(title=intern.title, url=intern.url, description="changed")]
    )
    assert stats.excluded == 0 and stats.changed_job_ids == [job.id]
    await db_session.refresh(verdict)
    assert verdict.override is True and verdict.passed is False


async def test_company_none_links_existing_company_case_insensitively(db_session):
    company = await make_company(db_session, name="Jane Street", slug=None, ats="custom")
    postings = [
        raw(source="hn", company_name="jane street", url="https://news.ycombinator.com/item?id=1"),
        raw(source="hn", company_name="Unknown Startup", url="https://news.ycombinator.com/item?id=2"),
    ]
    stats = await ingest.upsert_postings(db_session, None, postings)
    assert stats.inserted == 2
    jobs = {j.company_name: j for j in (await db_session.scalars(select(Job))).all()}
    assert jobs["jane street"].company_id == company.id
    assert jobs["Unknown Startup"].company_id is None


async def test_seed_watchlist_idempotent(db_session):
    inserted = await ingest.seed_watchlist(db_session)
    assert inserted == len(SEED_ENTRIES)
    assert await ingest.seed_watchlist(db_session) == 0
    companies = (await db_session.scalars(select(Company))).all()
    assert len(companies) == len(SEED_ENTRIES)
    assert len((await db_session.scalars(select(UserCompany))).all()) == len(SEED_ENTRIES)
    assert {c.category for c in companies} == {
        "Prop Trading & Low-Latency",
        "AI, Compilers & Data Infrastructure",
        "Crypto Infrastructure",
        BOARDS,
    }
    hn = next(c for c in companies if c.ats_type == "hn")
    assert "c++" in hn.slug
    assert next(c for c in companies if c.ats_type == "builtin").careers_url.startswith("https://builtin.com")


@pytest.fixture
def trust_example_hosts(monkeypatch):
    real_guard = tools.ensure_public_url

    async def guard(url, allowed=frozenset()):
        if (urlsplit(url).hostname or "").endswith(".example.com"):
            return None
        return await real_guard(url, allowed)

    monkeypatch.setattr(tools, "ensure_public_url", guard)


@respx.mock
async def test_verify_status_transitions(db_session, trust_example_hosts):
    ok = await make_company(db_session, "Good", "good")
    missing = await make_company(db_session, "Missing", "missing")
    broken = await make_company(db_session, "Broken", "broken")
    custom = Company(name="Custom", category="T", ats_type="custom", careers_url="https://c.example.com/jobs")
    empty_custom = Company(
        name="EmptyCustom", category="T", ats_type="custom", careers_url="https://e.example.com/"
    )
    db_session.add_all([custom, empty_custom])
    await db_session.flush()
    db_session.add_all(
        UserCompany(user_id=OWNER_ID, company_id=c.id, category="T") for c in (custom, empty_custom)
    )
    await db_session.commit()
    await make_company(db_session, "Off", "off", enabled=False)

    gh = "https://boards-api.greenhouse.io/v1/boards"
    respx.get(f"{gh}/good/jobs").respond(json=json.loads((ATS / "greenhouse_jobs.json").read_text()))
    respx.get(f"{gh}/missing/jobs").respond(404)
    respx.get(f"{gh}/broken/jobs").respond(500)
    respx.get("https://c.example.com/jobs").respond(text=(ATS / "generic_jsonld.html").read_text())
    respx.get("https://e.example.com/").respond(text="<html><body>nothing</body></html>")

    async with httpx.AsyncClient() as client:
        counts = await ingest.verify_companies(db_session, client)
    assert counts == {"ok": 2, "needs_discovery": 2, "failed": 1}
    statuses = {c.name: c for c in (await db_session.scalars(select(Company))).all()}
    assert statuses["Good"].verify_status == VerifyStatus.ok
    assert statuses["Missing"].verify_status == VerifyStatus.needs_discovery
    assert statuses["Broken"].verify_status == VerifyStatus.failed
    assert statuses["EmptyCustom"].verify_status == VerifyStatus.needs_discovery
    assert statuses["Custom"].verify_status == VerifyStatus.ok
    assert statuses["Good"].last_verified_at is not None and statuses["Broken"].verify_note
    assert statuses["Off"].verify_status == VerifyStatus.unverified
    assert ok.id and missing.id and broken.id


@respx.mock
async def test_scrape_company_end_to_end(db_session):
    company = await make_company(db_session, "Acme", "acme", "lever")
    respx.get("https://api.lever.co/v0/postings/acme").respond(
        json=json.loads((ATS / "lever_postings.json").read_text())
    )
    async with httpx.AsyncClient() as client:
        stats = await ingest.scrape_company(db_session, client, company)
    assert stats.inserted == 2
    assert company.last_scraped_at is not None
    jobs = (await db_session.scalars(select(Job))).all()
    assert {j.company_id for j in jobs} == {company.id}


@respx.mock
async def test_scrape_hn_company_uses_posting_company_names(db_session):
    hn = await make_company(db_session, "HN Who is Hiring", "c++,rust", "hn")
    respx.get("https://hn.algolia.com/api/v1/search_by_date").respond(
        json=json.loads((ATS / "hn_search.json").read_text())
    )
    respx.get("https://hn.algolia.com/api/v1/items/900002").respond(
        json=json.loads((ATS / "hn_item.json").read_text())
    )
    async with httpx.AsyncClient() as client:
        await ingest.scrape_company(db_session, client, hn)
    names = {j.company_name for j in (await db_session.scalars(select(Job))).all()}
    assert names == {"Acme Trading", "Rustly"}
