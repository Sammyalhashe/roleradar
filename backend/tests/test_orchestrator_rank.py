import hashlib
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from roleradar import db
from roleradar.ai.providers.base import AgentResult, LLMProvider, ProviderConfig
from roleradar.ai.providers.common import ProviderHTTPError, check_response
from roleradar.api.deps import save_app_settings
from roleradar.config import get_settings
from roleradar.models import (
    OWNER_ID,
    Company,
    Job,
    JobFilter,
    JobStatus,
    Provider,
    Ranking,
    Resume,
    SyncRun,
    User,
    UserCompany,
)
from roleradar.schemas import AppSettingsOut, SyncRequest, SyncRunOut
from roleradar.sync import orchestrator

LONG_DESCRIPTION = "Build low-latency trading systems in C++ and own them end to end. " * 5


class RecordingProvider(LLMProvider):
    def __init__(self):
        super().__init__(ProviderConfig(type="local", model="m", concurrency=1))
        self.ranked: list[tuple[str, str]] = []
        self.discoveries = 0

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


async def add_company(
    name: str, category: str, ats_type: str = "greenhouse", priority: str | None = None
) -> Company:
    async with db.sessionmaker()() as s:
        company = Company(name=name, category=category, ats_type=ats_type, slug=name.lower())
        s.add(company)
        await s.flush()
        s.add(UserCompany(user_id=OWNER_ID, company_id=company.id, category=category, priority=priority))
        await s.commit()
        return company


async def add_job(
    title: str,
    company: Company | None = None,
    description: str = LONG_DESCRIPTION,
    age_minutes: int = 0,
    company_name: str = "Acme",
    location: str = "NYC",
) -> Job:
    async with db.sessionmaker()() as s:
        job = Job(
            company_id=company.id if company else None,
            company_name=company.name if company else company_name,
            source="hn" if company is None else "greenhouse",
            canonical_url=f"https://x/{title}",
            title=title,
            normalized_title=title.lower(),
            location=location,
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


async def test_tiers_run_high_normal_discovered_aggregator_low(engine):
    resume = await add_resume("A")
    companies = {
        "low": await add_company("Lowco", "Trading", priority="low"),
        "builtin": await add_company("BuiltInNYC", "Boards", ats_type="builtin"),
        "discovered": await add_company("Newco", "AI Discovered"),
        "normal": await add_company("Normco", "Trading"),
        "high": await add_company("Highco", "Trading", priority="high"),
    }
    for age, (title, company) in enumerate(companies.items()):
        await add_job(title, company, age_minutes=age)
    await add_job("hn", None, age_minutes=10)

    async with db.sessionmaker()() as s:
        selection = await orchestrator._select_for_rank(s, resume, "local", "m", 250_000, 10)

    assert [j.title for j in selection.jobs] == ["high", "normal", "discovered", "hn", "builtin", "low"]
    assert selection.tiers == {0: 1, 1: 1, 2: 1, 3: 2, 4: 1}


async def test_refilter_excludes_jobs_outside_target_locations(engine):
    london = await add_job("London Engineer", location="London, UK")
    nyc = await add_job("NYC Engineer")
    async with db.sessionmaker()() as s:
        await save_app_settings(s, AppSettingsOut(prefilter_target_locations=["new york", "nyc"]))

    await orchestrator._refilter(await _progress())

    async with db.sessionmaker()() as s:
        london_row = await s.get(JobFilter, (OWNER_ID, london.id))
        nyc_row = await s.get(JobFilter, (OWNER_ID, nyc.id))
    assert not london_row.passed
    assert london_row.reason == 'location "London, UK" is outside target locations'
    assert nyc_row.passed

    async with db.sessionmaker()() as s:
        await save_app_settings(s, AppSettingsOut())
    await orchestrator._refilter(await _progress())

    async with db.sessionmaker()() as s:
        assert (await s.get(JobFilter, (OWNER_ID, london.id))).passed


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
    assert "1 selected (tier3=1) provider=local model=m" in log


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


class PreferenceProvider(RecordingProvider):
    def __init__(self, note: str | None = "- Prefers infra roles", fail: bool = False):
        super().__init__()
        self.note, self.fail = note, fail
        self.distill_prompts: list[str] = []
        self.rank_prompts: list[str] = []

    async def complete_json(self, system, user, json_schema, web_search=False):
        if "preferences" in json_schema.get("properties", {}):
            self.distill_prompts.append(user)
            if self.fail:
                raise RuntimeError("distill exploded")
            return {"preferences": self.note}
        self.rank_prompts.append(user)
        return await super().complete_json(system, user, json_schema)


async def rate_job(resume: Resume, job: Job, rating: str = "down", comment: str = "no thanks") -> None:
    async with db.sessionmaker()() as s:
        s.add(
            JobStatus(
                resume_id=resume.id,
                job_id=job.id,
                feedback=rating,
                feedback_note=comment,
                feedback_at=datetime.now(UTC),
            )
        )
        await s.commit()


async def stored_resume(resume: Resume) -> Resume:
    async with db.sessionmaker()() as s:
        return await s.get(Resume, resume.id)


async def test_sync_distills_new_ratings_once_per_resume_before_ranking(engine):
    rated, unrated = await add_resume("Rated"), await add_resume("Unrated")
    job = await add_job("scored")
    await rate_job(rated, job)
    provider = PreferenceProvider()
    progress = await _progress()

    await orchestrator._rank(progress, provider, "local", "m", [rated, unrated], AppSettingsOut())

    assert len(provider.distill_prompts) == 1 and "scored" in provider.distill_prompts[0]
    assert (await stored_resume(rated)).learned_preferences == "- Prefers infra roles"
    assert (await stored_resume(unrated)).learned_preferences in ("", None)
    note_in_prompt = [p for p in provider.rank_prompts if "- Prefers infra roles" in p]
    assert len(note_in_prompt) == 1 and '"Rated"' in note_in_prompt[0]
    assert "learned preferences updated" in await _log(progress)


async def test_sync_skips_distilling_when_no_rating_is_newer_than_the_note(engine):
    resume = await add_resume("A")
    await rate_job(resume, await add_job("scored"))
    provider = PreferenceProvider()

    await orchestrator._rank(await _progress(), provider, "local", "m", [resume], AppSettingsOut())
    await orchestrator._rank(
        await _progress(), provider, "local", "m", [await stored_resume(resume)], AppSettingsOut()
    )

    assert len(provider.distill_prompts) == 1


async def test_a_new_rating_after_the_last_distill_triggers_another_and_rescoring(engine):
    resume = await add_resume("A")
    job = await add_job("scored")
    provider = PreferenceProvider()
    await orchestrator._rank(await _progress(), provider, "local", "m", [resume], AppSettingsOut())
    assert (len(provider.distill_prompts), len(provider.ranked)) == (0, 1)

    await rate_job(resume, job)
    await orchestrator._rank(
        await _progress(), provider, "local", "m", [await stored_resume(resume)], AppSettingsOut()
    )

    assert len(provider.distill_prompts) == 1
    assert len(provider.ranked) == 2


async def test_a_distill_failure_is_logged_and_ranking_goes_ahead_with_the_old_note(engine):
    async with db.sessionmaker()() as s:
        resume = Resume(
            label="A",
            filename="r.md",
            file_type="md",
            file_path="/dev/null",
            extracted_text="text",
            content_hash="a",
            learned_preferences="- Old note",
        )
        s.add(resume)
        await s.commit()
    await rate_job(resume, await add_job("scored"))
    provider = PreferenceProvider(fail=True)
    progress = await _progress()

    await orchestrator._rank(progress, provider, "local", "m", [resume], AppSettingsOut())

    stored = await stored_resume(resume)
    assert (stored.learned_preferences, stored.preferences_updated_at) == ("- Old note", None)
    assert len(provider.ranked) == 1 and "- Old note" in provider.rank_prompts[0]
    assert "learned preferences" in await _log(progress) and "distill exploded" in await _log(progress)


async def test_changing_the_note_makes_scored_jobs_unranked_again(engine):
    resume = await add_resume("A")
    await add_job("scored")
    provider = PreferenceProvider()
    baseline = AppSettingsOut().comp_baseline
    await orchestrator._rank(await _progress(), provider, "local", "m", [resume], AppSettingsOut())
    async with db.sessionmaker()() as s:
        assert await orchestrator._jobs_needing_rank(s, resume, "local", "m", baseline, 10) == []

    async with db.sessionmaker()() as s:
        (await s.get(Resume, resume.id)).learned_preferences = "- New taste"
        await s.commit()

    async with db.sessionmaker()() as s:
        edited = await s.get(Resume, resume.id)
        picked = await orchestrator._jobs_needing_rank(s, edited, "local", "m", baseline, 10)
    assert [j.title for j in picked] == ["scored"]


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


async def test_selection_rescores_stale_jobs_before_new_ones_within_a_tier(engine):
    resume = await add_resume("A")
    normal = await add_company("Aaa", "Trading")
    high = await add_company("Hhh", "Trading", priority="high")
    stale = await add_job("stale", normal, age_minutes=60)
    await add_job("new", normal, age_minutes=0)
    await add_job("high-new", high, age_minutes=90)
    async with db.sessionmaker()() as s:
        s.add(
            Ranking(
                resume_id=resume.id,
                job_id=stale.id,
                resume_hash="old-profile",
                job_hash=stale.content_hash,
                provider="local",
                model="m",
                fit_score=50,
                verdict="Worth Applying",
            )
        )
        await s.commit()
        picked = await orchestrator._jobs_needing_rank(s, resume, "local", "m", 250_000, 3)

    assert [j.title for j in picked] == ["high-new", "stale", "new"]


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


class MeteredProvider(RecordingProvider):
    """Records fixed usage per call; optionally rejects every ranking call like an empty account."""

    def __init__(self, reject_with: ProviderHTTPError | None = None):
        super().__init__()
        self.reject_with = reject_with

    async def complete_json(self, system, user, json_schema):
        self.record_usage(1000, 100)
        if self.reject_with:
            raise self.reject_with
        return await super().complete_json(system, user, json_schema)

    async def run_agent(self, system, user, tools, max_steps=8):
        self.discoveries += 1
        self.record_usage(5000, 500, web_search=True)
        return AgentResult(text='{"roles": [], "boards": []}')


def payment_required() -> ProviderHTTPError:
    with pytest.raises(ProviderHTTPError) as caught:
        check_response(httpx.Response(402, text='{"error":"Insufficient USD or Diem balance"}'))
    return caught.value


async def run_sync(monkeypatch, provider, **options) -> SyncRun:
    async with db.sessionmaker()() as s:
        if await s.get(Provider, 1) is None:
            s.add(Provider(id=1, type="local", name="p", model="m", web_search=True, is_active=True))
            await s.commit()
    monkeypatch.setattr(orchestrator, "build_provider", lambda config: provider)
    progress = await _progress()
    request = SyncRequest(**{"scrape": False, "discover": False, "rank": False, **options})
    await orchestrator._run(progress.run_id, request)
    async with db.sessionmaker()() as s:
        return await s.get(SyncRun, progress.run_id)


async def test_out_of_credit_fails_the_sync_with_one_clear_error(engine, monkeypatch, caplog):
    await add_resume("A")
    for n in range(40):
        await add_job(f"job {n:02}")
    provider = MeteredProvider(reject_with=payment_required())

    with caplog.at_level("WARNING", logger="roleradar"):
        run = await run_sync(monkeypatch, provider, rank=True)

    assert run.status == "failed" and run.phase == "done"
    assert run.error.startswith("Ranking stopped: ") and "insufficient balance" in run.error
    assert provider.usage["calls"] <= 5
    [error_record] = [r for r in caplog.records if r.levelno >= 40]
    assert "insufficient balance" in error_record.getMessage() and error_record.exc_info is None
    assert run.stats["ai_usage"]["calls"] == provider.usage["calls"]


async def test_second_back_to_back_sync_skips_discovery(engine, monkeypatch):
    await add_resume("A")
    provider = MeteredProvider()

    first = await run_sync(monkeypatch, provider, discover=True)
    second = await run_sync(monkeypatch, provider, discover=True)

    assert provider.discoveries == 1
    assert first.status == second.status == "succeeded"
    assert any("AI discovery skipped (last ran 0h ago)" in line for line in second.log)
    assert not any("skipped" in line for line in first.log)


async def test_discovery_runs_again_once_the_interval_has_passed(engine, monkeypatch):
    await add_resume("A")
    provider = MeteredProvider()
    stale = datetime.now(UTC) - timedelta(hours=25)
    async with db.sessionmaker()() as s:
        (await s.get(User, OWNER_ID)).last_discovery_at = stale
        await s.commit()
    await run_sync(monkeypatch, provider, discover=True)
    assert provider.discoveries == 1

    recent = datetime.now(UTC) - timedelta(hours=3)
    async with db.sessionmaker()() as s:
        (await s.get(User, OWNER_ID)).last_discovery_at = recent
        await s.commit()
    skipped = await run_sync(monkeypatch, provider, discover=True)
    assert provider.discoveries == 1
    assert any("AI discovery skipped (last ran 3h ago)" in line for line in skipped.log)

    async with db.sessionmaker()() as s:
        await save_app_settings(s, AppSettingsOut(discovery_interval_hours=0))
    await run_sync(monkeypatch, provider, discover=True)
    assert provider.discoveries == 2


async def test_failed_discovery_does_not_start_the_interval(engine, monkeypatch):
    await add_resume("A")
    provider = MeteredProvider()

    async def broken_agent(system, user, tools, max_steps=8):
        raise RuntimeError("nope")

    monkeypatch.setattr(provider, "run_agent", broken_agent)
    await run_sync(monkeypatch, provider, discover=True)

    async with db.sessionmaker()() as s:
        assert (await s.get(User, OWNER_ID)).last_discovery_at is None


async def test_sync_reports_ai_usage_as_stats_and_final_log_line(engine, monkeypatch):
    await add_resume("A")
    await add_job("only job")
    provider = MeteredProvider()

    run = await run_sync(monkeypatch, provider, discover=True, rank=True)

    assert run.status == "succeeded"
    assert run.stats["ai_usage"] == {
        "calls": 2,
        "input_tokens": 6000,
        "output_tokens": 600,
        "web_search_calls": 1,
    }
    assert run.log[-1].endswith("AI usage: 2 calls (1 with web search), 6.0k input / 0.6k output tokens")
    assert run.stats["ranked"] == 1


async def test_sync_without_ai_calls_logs_no_usage_line(engine, monkeypatch):
    await add_resume("A")

    run = await run_sync(monkeypatch, MeteredProvider())

    assert "ai_usage" not in run.stats and not any("AI usage" in line for line in run.log)
    assert run.log[-1].endswith("Sync complete")


def test_usage_line_formats_counts_compactly():
    usage = {"calls": 412, "web_search_calls": 3, "input_tokens": 3_100_000, "output_tokens": 400_000}
    assert (
        orchestrator.usage_line(usage)
        == "AI usage: 412 calls (3 with web search), 3.1M input / 0.4M output tokens"
    )
    plain = {"calls": 1, "web_search_calls": 0, "input_tokens": 999, "output_tokens": 12}
    assert orchestrator.usage_line(plain) == "AI usage: 1 call, 999 input / 12 output tokens"
    mixed = {"calls": 1, "web_search_calls": 0, "input_tokens": 999, "output_tokens": 12_300}
    assert orchestrator.usage_line(mixed) == "AI usage: 1 call, 1.0k input / 12.3k output tokens"


class FlakyProvider(RecordingProvider):
    async def complete_json(self, system, user, json_schema):
        if "Title: broken" in user:
            raise ValueError("model said " + "x" * 400)
        return await super().complete_json(system, user, json_schema)


async def test_rank_failures_are_recorded_with_job_context(engine, monkeypatch):
    resume = await add_resume("A")
    await add_job("fine")
    broken = await add_job("broken", company_name="Globex")

    run = await run_sync(monkeypatch, FlakyProvider(), rank=True)

    [failure] = run.stats["rank_failures"]
    assert failure["resume_id"] == resume.id and failure["job_id"] == broken.id
    assert failure["company"] == "Globex" and failure["title"] == "broken"
    assert failure["error"].startswith("RankingError: ValueError: model said")
    assert len(failure["error"]) == 200
    assert run.stats["rank_errors"] == 1


async def test_rank_failure_list_is_capped_per_run(engine, monkeypatch):
    monkeypatch.setattr(orchestrator, "MAX_RANK_FAILURES", 2)
    monkeypatch.setattr(orchestrator.ranking, "MAX_CONSECUTIVE_FAILURES", 100)
    await add_resume("A")
    for n in range(4):
        await add_job(f"broken {n}")

    run = await run_sync(monkeypatch, FlakyProvider(), rank=True)

    assert run.stats["rank_errors"] == 4
    assert len(run.stats["rank_failures"]) == 2
