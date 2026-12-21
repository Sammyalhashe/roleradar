import httpx
import pytest
from sqlalchemy import select
from test_orchestrator_rank import RecordingProvider, _log, _progress, add_job, add_resume

from roleradar import db, ranking
from roleradar.ai.providers.base import LLMProvider, ProviderConfig
from roleradar.ai.providers.common import ProviderFatalError
from roleradar.api.deps import save_app_settings
from roleradar.config import get_settings
from roleradar.models import Job, JobStatus, Provider, Ranking, Resume
from roleradar.ranking import review
from roleradar.schemas import AppSettingsOut, SyncRequest
from roleradar.sync import orchestrator

BASELINE = AppSettingsOut().comp_baseline
RANK_MODEL = "fast"
REVIEW_MODEL = "big"


class Reviewer(LLMProvider):
    """Returns a fixed reassessment; per-title overrides and failures are configurable."""

    def __init__(self, reply: dict | None = None):
        super().__init__(ProviderConfig(type="local", model=REVIEW_MODEL, concurrency=1))
        self.reply = reply or {}
        self.prompts: list[str] = []
        self.fail_on: dict[str, Exception] = {}

    async def test_connection(self):
        raise NotImplementedError

    async def run_agent(self, system, user, tools, max_steps=8):
        raise NotImplementedError

    async def complete_json(self, system, user, json_schema, web_search=False):
        self.prompts.append(user)
        title = next(line for line in user.splitlines() if line.startswith("Title:")).removeprefix("Title: ")
        if title in self.fail_on:
            raise self.fail_on[title]
        return {
            "fit_score": 70,
            "verdict": "Worth Applying",
            "comp_reality_check": "reviewed",
            "comp_viability": 0.9,
            "why_it_fits_this_resume": "reviewed fit",
            "buzzword_decode": [],
            "missing_or_watchouts": [],
            **self.reply,
        }

    def reviewed_titles(self) -> list[str]:
        return [
            next(line for line in p.splitlines() if line.startswith("Title:")).removeprefix("Title: ")
            for p in self.prompts
        ]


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


async def seed(
    resume: Resume,
    title: str,
    score: int = 80,
    verdict: str = "Worth Applying",
    model: str = RANK_MODEL,
    reviewed_model: str | None = None,
    resume_hash: str | None = None,
) -> Job:
    job = await add_job(title)
    async with db.sessionmaker()() as s:
        s.add(
            Ranking(
                resume_id=resume.id,
                job_id=job.id,
                resume_hash=resume_hash or ranking.profile_hash(resume, BASELINE),
                job_hash=job.content_hash,
                provider="local",
                model=model,
                fit_score=score,
                verdict=verdict,
                comp_reality_check="first pass comp",
                comp_viability=0.8,
                why_it_fits_this_resume="first pass fit",
                buzzword_decode=[],
                missing_or_watchouts=[],
                reviewed_model=reviewed_model,
            )
        )
        await s.commit()
    return job


async def run_review(resume: Resume, reviewer: Reviewer, limit: int = 15) -> review.ReviewResult:
    return await review.review_rankings(
        db.sessionmaker(), reviewer, resume, BASELINE, limit, rank_provider="local", rank_model=RANK_MODEL
    )


async def stored(title: str) -> Ranking:
    async with db.sessionmaker()() as s:
        return (
            await s.execute(select(Ranking).join(Job, Job.id == Ranking.job_id).where(Job.title == title))
        ).scalar_one()


async def test_only_promising_unreviewed_rankings_are_selected_best_first(engine):
    resume = await add_resume("A")
    await seed(resume, "low worth", 61)
    await seed(resume, "strong", 95, "Strong Target")
    await seed(resume, "stretch high", 60, "Stretch / Pivot")
    await seed(resume, "stretch low", 59, "Stretch / Pivot")
    await seed(resume, "skip", 90, "Skip")
    await seed(resume, "done", 99, reviewed_model=REVIEW_MODEL)
    reviewer = Reviewer()

    await run_review(resume, reviewer)

    assert reviewer.reviewed_titles() == ["strong", "low worth", "stretch high"]


async def test_the_cap_keeps_the_highest_scores(engine):
    resume = await add_resume("A")
    for n, score in enumerate([70, 90, 80, 85]):
        await seed(resume, f"job {n}", score)
    reviewer = Reviewer()

    result = await run_review(resume, reviewer, limit=2)

    assert reviewer.reviewed_titles() == ["job 1", "job 3"]
    assert result.reviewed == 2


async def test_dismissed_other_model_and_stale_resume_rankings_are_skipped(engine):
    resume = await add_resume("A")
    dismissed = await seed(resume, "dismissed")
    await seed(resume, "other model", model="main")
    await seed(resume, "old profile", resume_hash="0" * 64)
    await seed(resume, "keep")
    async with db.sessionmaker()() as s:
        s.add(JobStatus(resume_id=resume.id, job_id=dismissed.id, status="dismissed"))
        await s.commit()
    reviewer = Reviewer()

    await run_review(resume, reviewer)

    assert reviewer.reviewed_titles() == ["keep"]


async def test_a_different_review_model_reviews_again(engine):
    resume = await add_resume("A")
    await seed(resume, "reviewed by someone else", reviewed_model="older-model")
    reviewer = Reviewer()

    await run_review(resume, reviewer)

    assert reviewer.reviewed_titles() == ["reviewed by someone else"]


async def test_review_rewrites_the_same_row_and_keeps_the_first_pass(engine):
    resume = await add_resume("A")
    await seed(resume, "job", 84)
    before = await stored("job")
    reviewer = Reviewer({"fit_score": 55, "verdict": "Stretch / Pivot"})

    result = await run_review(resume, reviewer)

    after = await stored("job")
    async with db.sessionmaker()() as s:
        count = len((await s.execute(select(Ranking))).scalars().all())
    assert count == 1 and after.id == before.id
    assert (after.fit_score, after.verdict) == (55, "Stretch / Pivot")
    assert after.reviewed_model == REVIEW_MODEL
    assert after.first_pass == {"fit_score": 84, "verdict": "Worth Applying"}
    assert after.why_it_fits_this_resume == "reviewed fit"
    assert after.created_at == before.created_at
    assert (result.reviewed, result.changed) == (1, 1)


async def test_an_unchanged_verdict_and_score_is_not_counted_as_changed(engine):
    resume = await add_resume("A")
    await seed(resume, "job", 70)

    result = await run_review(resume, Reviewer({"fit_score": 70}))

    assert (result.reviewed, result.changed) == (1, 0)
    assert (await stored("job")).reviewed_model == REVIEW_MODEL


async def test_the_reviewer_sees_the_job_prompt_and_the_first_pass(engine):
    resume = await add_resume("A")
    await seed(resume, "job", 84)
    reviewer = Reviewer()

    await run_review(resume, reviewer)

    [prompt] = reviewer.prompts
    assert "Title: job" in prompt and '## Resume: "A"' in prompt
    assert "first pass fit" in prompt and '"fit_score": 84' in prompt
    assert "Review this assessment; correct anything wrong and return the full assessment." in prompt


async def test_a_failing_job_keeps_its_first_pass_and_the_rest_still_run(engine):
    resume = await add_resume("A")
    await seed(resume, "breaks", 90)
    await seed(resume, "fine", 80)
    reviewer = Reviewer()
    reviewer.fail_on["breaks"] = RuntimeError("model fell over")

    result = await run_review(resume, reviewer)

    broken = await stored("breaks")
    assert (broken.fit_score, broken.reviewed_model, broken.first_pass) == (90, None, None)
    assert (await stored("fine")).reviewed_model == REVIEW_MODEL
    assert (result.reviewed, result.aborted) == (1, None)


async def test_a_fatal_provider_error_stops_the_pass_without_raising(engine):
    resume = await add_resume("A")
    for n in range(5):
        await seed(resume, f"job {n}", 90 - n)
    reviewer = Reviewer()
    reviewer.fail_on["job 0"] = ProviderFatalError(402, "no credit", "local")

    result = await run_review(resume, reviewer)

    assert result.aborted and "402" in result.aborted
    assert result.reviewed == 0 and len(reviewer.prompts) == 1


async def test_rewriting_a_row_with_rank_job_clears_the_review(engine):
    resume = await add_resume("A")
    job = await seed(resume, "job", 84, reviewed_model=REVIEW_MODEL)
    async with db.sessionmaker()() as s:
        row = (await s.execute(select(Ranking))).scalar_one()
        row.first_pass = {"fit_score": 84, "verdict": "Worth Applying"}
        await s.commit()

    class FirstPass(RecordingProvider):
        def __init__(self):
            super().__init__()
            self.config = ProviderConfig(type="local", model=RANK_MODEL, concurrency=1)

    async with db.sessionmaker()() as s:
        await ranking.rank_job(
            s, FirstPass(), await s.get(Resume, resume.id), await s.get(Job, job.id), BASELINE, force=True
        )

    row = await stored("job")
    assert (row.reviewed_model, row.first_pass) == (None, None)


async def test_sync_reviews_after_ranking_and_reports_progress(engine):
    resume = await add_resume("A")
    await add_job("job")
    provider = RecordingProvider()
    provider.config = ProviderConfig(type="local", model=RANK_MODEL, concurrency=1)
    reviewer = Reviewer({"fit_score": 40, "verdict": "Skip"})
    progress = await _progress()

    await orchestrator._rank(
        progress, provider, "local", RANK_MODEL, [resume], AppSettingsOut(), review_provider=reviewer
    )

    assert "[A] reviewed 1 (1 changed)" in await _log(progress)
    assert (await stored("job")).verdict == "Skip"


async def test_sync_without_a_review_provider_never_reviews(engine):
    resume = await add_resume("A")
    await add_job("job")
    provider = RecordingProvider()
    provider.config = ProviderConfig(type="local", model=RANK_MODEL, concurrency=1)

    await orchestrator._rank(await _progress(), provider, "local", RANK_MODEL, [resume], AppSettingsOut())

    assert (await stored("job")).reviewed_model is None


async def test_review_budget_comes_from_app_settings(engine):
    resume = await add_resume("A")
    for n in range(3):
        await add_job(f"job {n}")
    provider = RecordingProvider()
    provider.config = ProviderConfig(type="local", model=RANK_MODEL, concurrency=1)
    reviewer = Reviewer()

    await orchestrator._rank(
        await _progress(),
        provider,
        "local",
        RANK_MODEL,
        [resume],
        AppSettingsOut(max_review_per_sync=1),
        review_provider=reviewer,
    )

    assert len(reviewer.prompts) == 1


async def run_full_sync(monkeypatch, reviewer: Reviewer, review_model: str | None = REVIEW_MODEL):
    async with db.sessionmaker()() as s:
        s.add(
            Provider(
                type="local",
                name="p",
                model="main",
                rank_model=RANK_MODEL,
                review_model=review_model,
                is_active=True,
            )
        )
        await s.commit()

    def build(config: ProviderConfig):
        if config.model == REVIEW_MODEL:
            return reviewer
        built = RecordingProvider()
        built.config = config
        return built

    monkeypatch.setattr(orchestrator, "build_provider", build)
    progress = await _progress()
    await orchestrator._run(progress.run_id, SyncRequest(scrape=False, discover=False, rank=True))
    async with db.sessionmaker()() as s:
        from roleradar.models import SyncRun

        return await s.get(SyncRun, progress.run_id)


async def test_review_finishes_before_notifications_go_out(engine, monkeypatch):
    await add_resume("A")
    await add_job("job")
    seen: list[str | None] = []

    async def notify(user_id, app_settings, started_at):
        async with db.sessionmaker()() as s:
            seen.extend(r.reviewed_model for r in (await s.execute(select(Ranking))).scalars())

    monkeypatch.setattr(orchestrator, "_notify_new_matches", notify)

    run = await run_full_sync(monkeypatch, Reviewer())

    assert run.status == "succeeded"
    assert seen == [REVIEW_MODEL]


async def test_a_blank_review_model_skips_the_review_in_a_full_sync(engine, monkeypatch):
    await add_resume("A")
    await add_job("job")
    reviewer = Reviewer()

    run = await run_full_sync(monkeypatch, reviewer, review_model=None)

    assert run.status == "succeeded" and reviewer.prompts == []


async def test_a_crashing_reviewer_never_fails_the_sync(engine, monkeypatch):
    await add_resume("A")
    await add_job("job")
    reviewer = Reviewer()
    reviewer.fail_on["job"] = RuntimeError("boom")

    run = await run_full_sync(monkeypatch, reviewer)

    assert run.status == "succeeded"
    assert (await stored("job")).reviewed_model is None


async def test_a_fatal_review_error_is_logged_and_the_sync_still_succeeds(engine, monkeypatch):
    await add_resume("A")
    await add_job("job")
    reviewer = Reviewer()
    reviewer.fail_on["job"] = ProviderFatalError(402, "no credit", "local")

    run = await run_full_sync(monkeypatch, reviewer)

    assert run.status == "succeeded"
    assert any("review stopped" in line for line in run.log)


async def test_job_detail_exposes_the_review_fields(client):
    resume = await add_resume("A")
    job = await seed(resume, "job", 84)
    async with db.sessionmaker()() as s:
        s.add(Provider(type="local", name="p", model="main", rank_model=RANK_MODEL, is_active=True))
        await s.commit()
    await run_review(resume, Reviewer({"fit_score": 60}))

    body = (await client.get(f"/api/resumes/{resume.id}/jobs/{job.id}")).json()

    assert body["ranking"]["reviewed_model"] == REVIEW_MODEL
    assert body["ranking"]["first_pass"] == {"fit_score": 84, "verdict": "Worth Applying"}


async def test_settings_endpoint_round_trips_the_review_budget(client):
    async with db.sessionmaker()() as s:
        await save_app_settings(s, AppSettingsOut(max_review_per_sync=3))

    assert (await client.get("/api/settings")).json()["max_review_per_sync"] == 3
