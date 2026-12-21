import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx
import pytest
import respx
from mcp import Client
from sqlalchemy import select

from roleradar import db, mcp_server
from roleradar.ai import tools
from roleradar.ai.providers import LLMProvider, ProviderConfig
from roleradar.config import get_settings
from roleradar.coverletter import runner as cover_letter_runner
from roleradar.models import (
    OWNER_ID,
    Company,
    CoverLetter,
    Job,
    JobFilter,
    JobStatus,
    Provider,
    Ranking,
    Resume,
    SyncRun,
    UserCompany,
)
from roleradar.sync import orchestrator

EXPECTED_TOOLS = {
    "sync_status",
    "sync_log",
    "ranking_failures",
    "list_resumes",
    "list_providers",
    "list_watchlists",
    "job_detail",
    "top_matches",
    "get_matches_based_on_criteria",
    "dismiss_job",
    "set_job_status",
    "rate_job",
    "add_job",
    "add_to_watchlist",
    "start_sync",
    "cancel_sync",
    "generate_cover_letter",
    "get_cover_letter",
}
SECRET_KEY = "sk-live-0123456789abcdef"
VENICE = "https://venice.test/api/v1"
LONG_TEXT = "Build and operate low-latency trading systems. " * 80

JSON_LD_PAGE = """
<html><head><script type="application/ld+json">
{"@context": "https://schema.org", "@type": "JobPosting", "title": "Sales Engineer",
 "description": "<p>Demo our platform to quant desks.</p>",
 "hiringOrganization": {"@type": "Organization", "name": "Pagecorp"},
 "jobLocation": {"@type": "Place", "address": {"addressLocality": "New York", "addressRegion": "NY"}},
 "datePosted": "2026-12-01"}
</script></head><body>hi</body></html>
"""


@pytest.fixture
async def engine(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLERADAR_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ROLERADAR_MCP_TOKEN", raising=False)
    get_settings.cache_clear()
    engine = db.init_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    await db.create_all()
    yield engine
    await engine.dispose()
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def idle_orchestrator(monkeypatch):
    async def finished(run_id, request):
        return None

    monkeypatch.setattr(orchestrator, "_run", finished)
    monkeypatch.setattr(orchestrator, "_current", None)


@pytest.fixture(autouse=True)
def trust_example_hosts(monkeypatch):
    real_guard = tools.ensure_public_url

    async def guard(url, allowed=frozenset()):
        if (urlsplit(url).hostname or "").endswith(".example"):
            return None
        return await real_guard(url, allowed)

    monkeypatch.setattr(tools, "ensure_public_url", guard)


@pytest.fixture
def logger_state():
    logger = logging.getLogger("roleradar")
    saved = (logger.level, logger.propagate, list(logger.handlers))
    logger.handlers[:] = []
    mcp_server.RECENT_PROBLEMS.clear()
    yield logger
    logger.setLevel(saved[0])
    logger.propagate = saved[1]
    logger.handlers[:] = saved[2]


@pytest.fixture
async def seeded(engine):
    now = datetime.now(UTC)
    async with db.sessionmaker()() as s:
        quant = Resume(
            label="Quant",
            filename="q.md",
            file_type="md",
            file_path="/dev/null",
            extracted_text="PRIVATE RESUME BODY",
            content_hash="q",
            track_tags=["c++"],
            source_url="https://cv.example/q",
        )
        data = Resume(
            label="Data",
            filename="d.md",
            file_type="md",
            file_path="/dev/null",
            extracted_text="data",
            content_hash="d",
        )
        hrt = Company(name="HRT", category="Trading", ats_type="greenhouse", slug="hrt")
        s.add_all([quant, data, hrt])
        await s.flush()
        s.add(UserCompany(user_id=OWNER_ID, company_id=hrt.id, category="Trading"))
        specs = [
            ("HRT", hrt.id, "Low-latency C++ Engineer", 92, "Strong Target", "NYC", 2, "remote"),
            ("HRT", hrt.id, "Python Platform Engineer", 71, "Worth Applying", "NYC", 40, "hybrid"),
            ("Acme", None, "Backend Engineer", 55, "Stretch / Pivot", "London", 3, "onsite"),
            ("Acme", None, "Systems Engineer", 20, "Skip", "NYC", 1, "remote"),
        ]
        jobs = []
        for n, (company, company_id, title, score, verdict, location, age_days, mode) in enumerate(specs):
            job = Job(
                company_id=company_id,
                company_name=company,
                source="greenhouse",
                canonical_url=f"https://jobs.example/{n}",
                title=title,
                normalized_title=title.lower(),
                location=location,
                work_mode=mode,
                description=LONG_TEXT,
                content_hash=f"h{n}",
                posted_at=now - timedelta(days=age_days),
            )
            s.add(job)
            jobs.append((job, score, verdict))
        await s.flush()
        for job, score, verdict in jobs:
            s.add(
                Ranking(
                    resume_id=quant.id,
                    job_id=job.id,
                    resume_hash="r",
                    job_hash=job.content_hash,
                    provider="local",
                    model="m",
                    fit_score=score,
                    verdict=verdict,
                    comp_reality_check="pay is fine " * 40,
                    why_it_fits_this_resume="because " * 100,
                    missing_or_watchouts=["no Rust"],
                )
            )
        await s.commit()
        return {"quant": quant.id, "data": data.id, "jobs": [j.id for j, _, _ in jobs]}


class FreshClient:
    """One in-memory session per call: the SDK's task groups cannot span a fixture boundary."""

    async def list_tools(self):
        async with Client(mcp_server.mcp) as c:
            return await c.list_tools()

    async def call_tool(self, name, arguments):
        async with Client(mcp_server.mcp) as c:
            return await c.call_tool(name, arguments)


@pytest.fixture
def client(engine):
    return FreshClient()


async def call(client: FreshClient, tool: str, /, **arguments):
    result = await client.call_tool(tool, arguments)
    text = result.content[0].text
    return (text if result.is_error else json.loads(text)), result.is_error


async def ok(client: FreshClient, tool: str, /, **arguments):
    payload, is_error = await call(client, tool, **arguments)
    assert not is_error, payload
    return payload


async def test_every_planned_tool_is_listed(client):
    listed = await client.list_tools()
    assert {t.name for t in listed.tools} == EXPECTED_TOOLS


async def test_list_resumes_reports_stale_counts_without_resume_text(client, seeded):
    resumes = (await ok(client, "list_resumes"))["resumes"]
    assert [r["label"] for r in resumes] == ["Quant", "Data"]
    quant = resumes[0]
    assert quant["source_url"] == "https://cv.example/q"
    assert quant["track_tags"] == ["c++"]
    assert quant["stale_ranking_count"] == 4
    assert "PRIVATE RESUME BODY" not in json.dumps(resumes)


async def test_top_matches_orders_by_fit_and_accepts_a_label(client, seeded):
    top = await ok(client, "top_matches", resume="quant", limit=2)
    assert [j["title"] for j in top["jobs"]] == ["Low-latency C++ Engineer", "Python Platform Engineer"]
    assert top["jobs"][0]["fit_score"] == 92
    assert top["jobs"][0]["verdict"] == "Strong Target"


async def test_top_matches_accepts_an_id_and_filters_by_verdict(client, seeded):
    top = await ok(client, "top_matches", resume=seeded["quant"], verdict="skip")
    assert [j["title"] for j in top["jobs"]] == ["Systems Engineer"]


async def test_unranked_resume_has_no_top_matches(client, seeded):
    assert (await ok(client, "top_matches", resume="Data"))["jobs"] == []


async def test_unknown_resume_is_a_clear_tool_error(client, seeded):
    message, is_error = await call(client, "top_matches", resume="Nope")
    assert is_error and "No resume matches 'Nope'" in message
    assert "Quant" in message
    assert "Traceback" not in message


async def test_omitted_resume_is_ambiguous_with_two_active_resumes(client, seeded):
    message, is_error = await call(client, "top_matches")
    assert is_error and "resume" in message.lower()


async def test_criteria_search_filters_by_min_fit_verdict_and_company(client, seeded):
    by_fit = await ok(client, "get_matches_based_on_criteria", resume="Quant", min_fit=70)
    assert [j["fit_score"] for j in by_fit["jobs"]] == [92, 71]

    by_verdict = await ok(
        client, "get_matches_based_on_criteria", resume="Quant", verdict=["Strong Target", "stretch"]
    )
    assert {j["title"] for j in by_verdict["jobs"]} == {"Low-latency C++ Engineer", "Backend Engineer"}

    by_company = await ok(client, "get_matches_based_on_criteria", resume="Quant", company="hrt")
    assert {j["company"] for j in by_company["jobs"]} == {"HRT"}
    assert by_company["total"] == 2


async def test_criteria_search_filters_by_recency_work_mode_and_location(client, seeded):
    recent = await ok(client, "get_matches_based_on_criteria", resume="Quant", posted_since_days=7)
    assert {j["title"] for j in recent["jobs"]} == {
        "Low-latency C++ Engineer",
        "Backend Engineer",
        "Systems Engineer",
    }
    remote = await ok(client, "get_matches_based_on_criteria", resume="Quant", work_mode=["remote"])
    assert {j["title"] for j in remote["jobs"]} == {"Low-latency C++ Engineer", "Systems Engineer"}
    nyc = await ok(client, "get_matches_based_on_criteria", resume="Quant", location_scope="nyc")
    assert "Backend Engineer" not in {j["title"] for j in nyc["jobs"]}


async def test_criteria_search_rejects_unknown_verdicts(client, seeded):
    message, is_error = await call(
        client, "get_matches_based_on_criteria", resume="Quant", verdict=["Amazing"]
    )
    assert is_error and "Amazing" in message and "Strong Target" in message


async def test_criteria_search_limits_results_and_reports_the_total(client, seeded):
    result = await ok(client, "get_matches_based_on_criteria", resume="Quant", limit=1)
    assert result["total"] == 4 and len(result["jobs"]) == 1


async def test_long_text_is_truncated_unless_full_is_requested(client, seeded):
    job_id = seeded["jobs"][0]
    short = await ok(client, "job_detail", job_id=job_id, resume="Quant")
    full = await ok(client, "job_detail", job_id=job_id, resume="Quant", full=True)
    assert len(short["description"]) < len(full["description"]) == len(LONG_TEXT)
    assert short["description"].endswith("…")
    assert len(short["why_it_fits"]) < len(full["why_it_fits"])
    assert short["watchouts"] == ["no Rust"]
    assert short["status"] == "unreviewed"


async def test_job_detail_of_a_missing_job_is_a_tool_error(client, seeded):
    message, is_error = await call(client, "job_detail", job_id=9999, resume="Quant")
    assert is_error and "Job not found" in message


async def test_dismiss_without_resume_dismisses_for_all_and_set_status_undoes_it(client, seeded):
    job_id = seeded["jobs"][0]
    dismissed = await ok(client, "dismiss_job", job_id=job_id, reason="stale posting")
    assert dismissed["status"] == "dismissed"
    assert set(dismissed["resumes"]) == {"Quant", "Data"}

    async with db.sessionmaker()() as s:
        rows = (await s.execute(select(JobStatus).where(JobStatus.job_id == job_id))).scalars().all()
    assert {(r.status, r.note) for r in rows} == {("dismissed", "stale posting")}

    top = await ok(client, "top_matches", resume="Quant", limit=10)
    assert job_id not in {j["id"] for j in top["jobs"]}

    await ok(client, "set_job_status", job_id=job_id, status="unreviewed")
    top = await ok(client, "top_matches", resume="Quant", limit=10)
    assert job_id in {j["id"] for j in top["jobs"]}
    async with db.sessionmaker()() as s:
        rows = (await s.execute(select(JobStatus).where(JobStatus.job_id == job_id))).scalars().all()
    assert {(r.status, r.note) for r in rows} == {("unreviewed", None)}


async def test_dismiss_for_one_resume_leaves_the_other_alone(client, seeded):
    job_id = seeded["jobs"][1]
    await ok(client, "dismiss_job", job_id=job_id, resume="Data")
    async with db.sessionmaker()() as s:
        rows = (await s.execute(select(JobStatus).where(JobStatus.job_id == job_id))).scalars().all()
    assert [(r.resume_id, r.status) for r in rows] == [(seeded["data"], "dismissed")]


async def test_rate_job_records_feedback_without_touching_status(client, seeded):
    job_id = seeded["jobs"][0]
    await ok(client, "set_job_status", job_id=job_id, status="saved", resume="Quant")

    rated = await ok(
        client, "rate_job", job_id=job_id, rating="down", comment="Too much on-call", resume="Quant"
    )

    assert rated == {"job_id": job_id, "rating": "down", "resumes": ["Quant"]}
    async with db.sessionmaker()() as s:
        row = await s.get(JobStatus, (seeded["quant"], job_id))
    assert (row.status, row.feedback, row.feedback_note) == ("saved", "down", "Too much on-call")
    assert row.feedback_at is not None


async def test_rate_job_without_a_resume_rates_for_all_active_resumes_and_null_clears(client, seeded):
    job_id = seeded["jobs"][1]
    both = await ok(client, "rate_job", job_id=job_id, rating="up")
    assert set(both["resumes"]) == {"Quant", "Data"}

    await ok(client, "rate_job", job_id=job_id, rating=None, resume="Data")
    async with db.sessionmaker()() as s:
        rows = (await s.execute(select(JobStatus).where(JobStatus.job_id == job_id))).scalars().all()
    assert {(r.resume_id, r.feedback) for r in rows} == {(seeded["quant"], "up"), (seeded["data"], None)}


async def test_rate_job_rejects_unknown_ratings_and_missing_jobs(client, seeded):
    _, bad_rating = await call(client, "rate_job", job_id=seeded["jobs"][0], rating="meh")
    message, missing = await call(client, "rate_job", job_id=9999, rating="up")
    assert bad_rating and missing and "Job not found" in message


async def test_dismissing_a_missing_job_is_a_tool_error(client, seeded):
    message, is_error = await call(client, "dismiss_job", job_id=9999)
    assert is_error and "Job not found" in message


async def test_set_job_status_rejects_unknown_status(client, seeded):
    _, is_error = await call(client, "set_job_status", job_id=seeded["jobs"][0], status="maybe")
    assert is_error


async def test_writes_are_audited_with_redacted_arguments(client, seeded, caplog):
    with caplog.at_level(logging.INFO, logger="roleradar.mcp"):
        await ok(client, "dismiss_job", job_id=seeded["jobs"][0], reason="x" * 500)
    [line] = [r.getMessage() for r in caplog.records if r.name == "roleradar.mcp"]
    assert line.startswith("write tool=dismiss_job args=")
    assert "job_id" in line and "result=" in line
    assert "x" * 200 not in line


async def test_reads_are_not_audited(client, seeded, caplog):
    with caplog.at_level(logging.INFO, logger="roleradar.mcp"):
        await ok(client, "list_resumes")
    assert not [r for r in caplog.records if r.name == "roleradar.mcp"]


async def test_add_job_from_a_json_ld_page_creates_a_manual_job_that_bypasses_the_prefilter(client, engine):
    with respx.mock() as web:
        web.get("https://careers.example/jobs/42").respond(
            200, text=JSON_LD_PAGE, headers={"content-type": "text/html"}
        )
        added = await ok(client, "add_job", url="https://careers.example/jobs/42")
    assert added["created"] is True
    async with db.sessionmaker()() as s:
        job = await s.get(Job, added["job_id"])
        verdict = await s.get(JobFilter, (OWNER_ID, job.id))
    assert (job.source, job.title, job.company_name) == ("manual", "Sales Engineer", "Pagecorp")
    assert verdict.passed is False
    assert verdict.override is True
    assert "Demo our platform" in job.description


async def test_add_job_without_json_ld_or_fields_asks_for_them(client, engine):
    with respx.mock() as web:
        web.get("https://careers.example/plain").respond(
            200, text="<html><body>no data</body></html>", headers={"content-type": "text/html"}
        )
        message, is_error = await call(client, "add_job", url="https://careers.example/plain")
    assert is_error
    assert "title" in message and "company" in message and "description" in message


async def test_add_job_with_no_input_is_an_error(client, engine):
    _, is_error = await call(client, "add_job")
    assert is_error


async def test_add_job_with_manual_fields_needs_no_network(client, engine):
    added = await ok(
        client,
        "add_job",
        title="Staff Engineer",
        company="Initech",
        description="Own the order gateway. " * 20,
        location="Remote",
    )
    async with db.sessionmaker()() as s:
        job = await s.get(Job, added["job_id"])
        verdict = await s.get(JobFilter, (OWNER_ID, job.id))
    assert (job.source, job.company_name, job.location) == ("manual", "Initech", "Remote")
    assert verdict.override is True
    again = await ok(
        client,
        "add_job",
        title="Staff Engineer",
        company="Initech",
        description="Own the order gateway. " * 20,
        location="Remote",
    )
    assert again["job_id"] == added["job_id"] and again["created"] is False


async def test_add_job_blocks_private_addresses(client, engine):
    message, is_error = await call(client, "add_job", url="http://127.0.0.1:9/admin")
    assert is_error and "blocked" in message.lower()


async def test_add_job_rank_now_says_it_spends_credit(client, seeded, monkeypatch):
    class Ranker:
        usage = {"calls": 1}
        config = type("Config", (), {"type": "local", "model": "m"})()

    async with db.sessionmaker()() as s:
        s.add(Provider(type="local", name="P", model="m", is_active=True))
        await s.commit()
    ranked: list[int] = []

    async def fake_rank_job(session, provider, resume, job, comp_baseline, force=False):
        ranked.append(resume.id)
        return Ranking(fit_score=88, verdict="Strong Target")

    monkeypatch.setattr(mcp_server.ranking, "rank_job", fake_rank_job)
    monkeypatch.setattr(mcp_server, "build_provider", lambda config: Ranker())
    added = await ok(
        client,
        "add_job",
        title="Staff Engineer",
        company="Initech",
        description="Own the order gateway. " * 20,
        rank_now=True,
        resume="Quant",
    )
    assert ranked == [seeded["quant"]]
    assert added["ranked"] == [{"resume": "Quant", "fit_score": 88, "verdict": "Strong Target"}]
    assert "credit" in added["note"].lower()


async def test_add_to_watchlist_verifies_the_board_and_reports_the_result(client, engine):
    with respx.mock() as web:
        web.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true").respond(
            200, json={"jobs": [{"id": 1, "title": "Engineer"}, {"id": 2, "title": "Other"}]}
        )
        added = await ok(
            client, "add_to_watchlist", name="Acme", category="Trading", ats_type="greenhouse", slug="acme"
        )
    assert added["created"] is True
    assert added["verify_status"] == "ok"
    assert "2 jobs" in added["verify_note"]
    async with db.sessionmaker()() as s:
        company = (await s.execute(select(Company).where(Company.name == "Acme"))).scalar_one()
    assert company.verify_status == "ok"


async def test_add_to_watchlist_reports_a_bad_slug_immediately(client, engine):
    with respx.mock() as web:
        web.get("https://boards-api.greenhouse.io/v1/boards/nope/jobs?content=true").respond(404)
        added = await ok(
            client, "add_to_watchlist", name="Nope", category="Trading", ats_type="greenhouse", slug="nope"
        )
    assert added["verify_status"] == "needs_discovery"
    assert "404" in added["verify_note"]


async def test_add_to_watchlist_returns_the_existing_company_for_a_duplicate(client, seeded):
    again = await ok(
        client, "add_to_watchlist", name="hrt", category="Other", ats_type="greenhouse", slug="other"
    )
    assert again["created"] is False and again["name"] == "HRT"
    by_board = await ok(
        client, "add_to_watchlist", name="HRT Two", category="Other", ats_type="greenhouse", slug="hrt"
    )
    assert by_board["created"] is False and by_board["name"] == "HRT"
    async with db.sessionmaker()() as s:
        assert len((await s.execute(select(Company))).scalars().all()) == 1


async def test_add_to_watchlist_needs_a_board_or_url(client, engine):
    _, is_error = await call(client, "add_to_watchlist", name="Ghost", category="Trading")
    assert is_error


async def test_list_watchlists_groups_by_category_with_job_counts(client, seeded):
    grouped = (await ok(client, "list_watchlists"))["categories"]
    assert list(grouped) == ["Trading"]
    [hrt] = grouped["Trading"]
    assert (hrt["name"], hrt["job_count"], hrt["verify_status"]) == ("HRT", 2, "unverified")


async def test_list_providers_masks_keys_and_marks_the_active_one(client, engine):
    from roleradar import secrets_store

    async with db.sessionmaker()() as s:
        s.add(
            Provider(
                type="venice",
                name="Venice",
                model="m",
                api_key_enc=secrets_store.encrypt(SECRET_KEY),
                is_active=True,
            )
        )
        await s.commit()
    payload = await ok(client, "list_providers")
    assert SECRET_KEY not in json.dumps(payload)
    [provider] = payload["providers"]
    assert provider["api_key_masked"] == "sk-…cdef"
    assert payload["active"] == "Venice"


async def test_sync_status_without_runs(client, engine):
    status = await ok(client, "sync_status")
    assert status == {"running": False, "run": None}


async def test_sync_status_reports_progress_and_ai_usage(client, engine):
    async with db.sessionmaker()() as s:
        s.add(
            SyncRun(
                status="succeeded",
                phase="done",
                progress_done=5,
                progress_total=5,
                stats={
                    "ranked": 4,
                    "rank_errors": 1,
                    "ai_usage": {"calls": 5},
                    "rank_failures": [{"job_id": 1}],
                },
                log=["a"],
                error=None,
            )
        )
        await s.commit()
    run = (await ok(client, "sync_status"))["run"]
    assert (run["status"], run["phase"], run["progress"]) == ("succeeded", "done", {"done": 5, "total": 5})
    assert run["stats"]["ai_usage"] == {"calls": 5}
    assert "rank_failures" not in run["stats"]
    assert run["rank_failure_count"] == 1


async def test_sync_log_returns_the_run_tail_and_app_warnings(client, engine, logger_state):
    from roleradar.main import configure_logging

    async with db.sessionmaker()() as s:
        s.add(SyncRun(status="running", phase="scraping", stats={}, log=[f"line {n}" for n in range(100)]))
        await s.commit()
    configure_logging()
    logging.getLogger("roleradar.ranking").warning("ranking failed for job 7")
    logging.getLogger("roleradar.ranking").info("not a problem")

    result = await ok(client, "sync_log", lines=3)
    assert result["run_log"] == ["line 97", "line 98", "line 99"]
    assert [p["message"] for p in result["recent_problems"]] == ["ranking failed for job 7"]
    assert result["recent_problems"][0]["level"] == "WARNING"


async def test_configure_logging_keeps_a_single_buffering_handler(logger_state):
    from roleradar.main import configure_logging

    configure_logging()
    configure_logging()
    buffers = [h for h in logger_state.handlers if isinstance(h, mcp_server.BufferedStreamHandler)]
    assert len(buffers) == 1


async def test_ranking_failures_come_from_the_run_stats(client, engine):
    failures = [
        {"resume_id": 1, "job_id": n, "company": "Acme", "title": f"t{n}", "error": "boom"} for n in range(5)
    ]
    async with db.sessionmaker()() as s:
        s.add(SyncRun(status="failed", phase="done", stats={"rank_failures": failures, "rank_errors": 5}))
        await s.commit()
    result = await ok(client, "ranking_failures", limit=2)
    assert result["total"] == 5
    assert [f["job_id"] for f in result["failures"]] == [0, 1]


async def test_start_sync_is_refused_when_the_provider_has_no_credit(client, engine):
    async with db.sessionmaker()() as s:
        s.add(Provider(type="venice", name="Venice", model="m", base_url=VENICE, is_active=True))
        await s.commit()
    with respx.mock() as web:
        web.get(f"{VENICE}/api_keys/rate_limits").respond(200, json={"data": {"balances": {"USD": 0}}})
        message, is_error = await call(client, "start_sync", rank=True)
    assert is_error
    assert "$0.00" in message and "force" in message


async def test_start_sync_force_skips_the_credit_check(client, engine):
    async with db.sessionmaker()() as s:
        s.add(Provider(type="venice", name="Venice", model="m", base_url=VENICE, is_active=True))
        await s.commit()
    with respx.mock(assert_all_called=False) as web:
        route = web.get(f"{VENICE}/api_keys/rate_limits")
        started = await ok(client, "start_sync", force=True)
    assert started["status"] == "running" and not route.called


async def test_start_sync_scrape_only_runs_without_a_credit_check(client, engine):
    started = await ok(client, "start_sync", discover=False, rank=False)
    assert started["options"] == {
        "scrape": True,
        "discover": False,
        "rank": False,
        "resume_ids": None,
        "company_ids": None,
    }


async def test_start_sync_for_one_resume_targets_it(client, seeded):
    started = await ok(client, "start_sync", discover=False, rank=False, resume="Data")
    assert started["options"]["resume_ids"] == [seeded["data"]]


async def test_start_sync_reports_the_sync_that_is_already_running(client, engine, monkeypatch):
    release = asyncio.Event()

    async def blocked(run_id, request):
        await release.wait()

    monkeypatch.setattr(orchestrator, "_run", blocked)
    await ok(client, "start_sync", discover=False, rank=False)
    async with db.sessionmaker()() as s:
        run = (await s.execute(select(SyncRun))).scalar_one()
        run.phase, run.progress_done, run.progress_total = "scraping", 3, 10
        await s.commit()
    message, is_error = await call(client, "start_sync", discover=False, rank=False)
    release.set()
    await asyncio.sleep(0)
    assert is_error
    assert "already in progress" in message and "scraping" in message and "3/10" in message


async def test_cancel_sync_cancels_the_running_sync(client, engine, monkeypatch):
    release = asyncio.Event()

    async def blocked(run_id, request):
        await release.wait()

    monkeypatch.setattr(orchestrator, "_run", blocked)
    started = await ok(client, "start_sync", discover=False, rank=False)
    cancelled = await ok(client, "cancel_sync")
    assert cancelled["run_id"] == started["run_id"]
    await asyncio.gather(orchestrator._current[1], return_exceptions=True)
    assert not orchestrator.is_running()


async def test_cancel_sync_with_nothing_running_is_a_tool_error(client, engine):
    message, is_error = await call(client, "cancel_sync")
    assert is_error and "No sync is running" in message


# ----------------------------------------------------------- HTTP endpoint


@pytest.fixture
async def http(engine, tmp_path, monkeypatch):
    async def serve(token: str | None = None):
        if token:
            monkeypatch.setenv("ROLERADAR_MCP_TOKEN", token)
        get_settings.cache_clear()
        from roleradar.main import create_app

        app = create_app(frontend_dist=tmp_path / "no-dist")
        manager = app.state.mcp_session_manager
        return app, manager

    return serve


MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
}


async def rpc(c: httpx.AsyncClient, method: str, params: dict | None = None, **headers):
    body = {"jsonrpc": "2.0", "id": 2, "method": method, "params": params or {}}
    return await c.post("/mcp", json=body, headers={**MCP_HEADERS, **headers})


async def test_endpoint_lists_every_tool_over_http(http):
    app, manager = await http()
    async with (
        manager.run(),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c,
    ):
        init = await c.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)
        assert init.status_code == 200
        assert init.json()["result"]["serverInfo"]["name"] == "roleradar"
        listed = await rpc(c, "tools/list")
    assert listed.status_code == 200
    assert {t["name"] for t in listed.json()["result"]["tools"]} == EXPECTED_TOOLS


async def test_endpoint_calls_a_tool_over_http(http, seeded):
    app, manager = await http()
    async with (
        manager.run(),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c,
    ):
        called = await rpc(c, "tools/call", {"name": "list_resumes", "arguments": {}})
    text = called.json()["result"]["content"][0]["text"]
    assert [r["label"] for r in json.loads(text)["resumes"]] == ["Quant", "Data"]


async def test_endpoint_is_open_when_no_token_is_configured(http):
    app, manager = await http()
    async with (
        manager.run(),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c,
    ):
        assert (await rpc(c, "tools/list")).status_code == 200


@pytest.mark.parametrize("header", [None, "Bearer wrong", "Basic s3cret", "s3cret"])
async def test_endpoint_rejects_missing_or_wrong_bearer(http, header):
    app, manager = await http(token="s3cret")
    headers = {"Authorization": header} if header else {}
    async with (
        manager.run(),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c,
    ):
        resp = await rpc(c, "tools/list", **headers)
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"


async def test_endpoint_accepts_the_right_bearer(http):
    app, manager = await http(token="s3cret")
    async with (
        manager.run(),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c,
    ):
        resp = await rpc(c, "tools/list", Authorization="Bearer s3cret")
    assert resp.status_code == 200


async def test_endpoint_honours_the_allowed_hosts_setting(http, monkeypatch):
    monkeypatch.setenv("ROLERADAR_ALLOWED_HOSTS", "roleradar.example,localhost")
    app, manager = await http()
    async with manager.run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://roleradar.example"
        ) as c:
            assert (await rpc(c, "tools/list")).status_code == 200
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://evil.example"
        ) as c:
            assert (await rpc(c, "tools/list")).status_code == 400


async def test_the_spa_catch_all_does_not_shadow_the_endpoint(http, tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>spa</html>")
    from roleradar.main import create_app

    app = create_app(frontend_dist=dist)
    async with (
        app.state.mcp_session_manager.run(),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c,
    ):
        assert (await rpc(c, "tools/list")).status_code == 200
        assert (await c.get("/anything")).text == "<html>spa</html>"


class LetterProvider(LLMProvider):
    def __init__(self):
        self.config = ProviderConfig(type="local", model="m")
        self.gate: asyncio.Event | None = None
        self.users: list[str] = []

    async def test_connection(self):
        raise NotImplementedError

    async def run_agent(self, system, user, tools, max_steps=8):
        raise NotImplementedError

    async def complete_json(self, system, user, json_schema, web_search=False):
        self.users.append(user)
        if self.gate:
            await self.gate.wait()
        return {"letter": "Dear Acme,\n\nHire me."}


@pytest.fixture
def letters(monkeypatch):
    fake = LetterProvider()
    monkeypatch.setattr(cover_letter_runner, "build_provider", lambda config: fake)
    return fake


async def _activate_provider() -> None:
    async with db.sessionmaker()() as s:
        s.add(Provider(type="local", name="P", model="m", is_active=True))
        await s.commit()


async def test_generate_cover_letter_returns_the_letter_and_says_it_spends_credit(
    client, seeded, letters, caplog
):
    await _activate_provider()
    with caplog.at_level(logging.INFO, logger="roleradar.mcp"):
        result = await ok(client, "generate_cover_letter", job_id=seeded["jobs"][0], resume="quant")
    assert result["status"] == "ready"
    assert result["letter"] == "Dear Acme,\n\nHire me."
    assert "credit" in result["note"]
    assert any("tool=generate_cover_letter" in r.getMessage() for r in caplog.records)
    await cover_letter_runner.wait_idle()


async def test_generate_cover_letter_passes_notes_and_reports_pending_after_the_wait(
    client, seeded, letters, monkeypatch
):
    await _activate_provider()
    monkeypatch.setattr(mcp_server, "COVER_LETTER_WAIT_SECONDS", 0.2)
    letters.gate = asyncio.Event()
    pending = await ok(client, "generate_cover_letter", job_id=seeded["jobs"][0], resume=seeded["quant"])
    assert pending["status"] == "pending"
    assert "letter" not in pending

    letters.gate.set()
    await cover_letter_runner.wait_idle()
    fetched = await ok(client, "get_cover_letter", job_id=seeded["jobs"][0], resume=seeded["quant"])
    assert fetched["status"] == "ready" and fetched["letter"].startswith("Dear Acme")

    await ok(
        client, "generate_cover_letter", job_id=seeded["jobs"][0], resume="quant", instructions="shorter"
    )
    await cover_letter_runner.wait_idle()
    assert "Revise this draft: shorter" in letters.users[-1]


async def test_generate_cover_letter_keeps_hand_edits_unless_forced(client, seeded, letters):
    await _activate_provider()
    job_id = seeded["jobs"][0]
    await ok(client, "generate_cover_letter", job_id=job_id, resume="quant")
    await cover_letter_runner.wait_idle()
    async with db.sessionmaker()() as s:
        letter = (await s.execute(select(CoverLetter))).scalar_one()
        letter.body, letter.edited = "My own words.", True
        await s.commit()

    message, is_error = await call(client, "generate_cover_letter", job_id=job_id, resume="quant")
    assert is_error and "force" in message
    assert (await ok(client, "get_cover_letter", job_id=job_id, resume="quant"))["letter"] == "My own words."

    forced = await ok(client, "generate_cover_letter", job_id=job_id, resume="quant", force=True)
    assert forced["letter"].startswith("Dear Acme")
    await cover_letter_runner.wait_idle()


async def test_generate_cover_letter_without_a_provider_is_a_clear_error(client, seeded, letters):
    message, is_error = await call(client, "generate_cover_letter", job_id=seeded["jobs"][0], resume="quant")
    assert is_error and "provider" in message.lower()


async def test_generate_cover_letter_rejects_unknown_job_and_resume(client, seeded, letters):
    await _activate_provider()
    _, job_error = await call(client, "generate_cover_letter", job_id=9999, resume="quant")
    _, resume_error = await call(client, "generate_cover_letter", job_id=seeded["jobs"][0], resume="Nope")
    assert job_error and resume_error


async def test_get_cover_letter_is_free_and_reports_when_none_exists(client, seeded, caplog):
    with caplog.at_level(logging.INFO, logger="roleradar.mcp"):
        result = await ok(client, "get_cover_letter", job_id=seeded["jobs"][0], resume="quant")
    assert result == {"status": "none"}
    assert not [r for r in caplog.records if r.name == "roleradar.mcp"]
