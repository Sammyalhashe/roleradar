import httpx
import pytest
from sqlalchemy import select, text
from test_orchestrator_rank import RecordingProvider, _progress, add_job, add_resume

from roleradar import db
from roleradar.ai.providers.base import LLMProvider, ProviderConfig
from roleradar.api import deps
from roleradar.config import get_settings
from roleradar.coverletter import runner as letter_runner
from roleradar.models import CoverLetter, Job, Provider, Ranking, Resume
from roleradar.ranking import profile_hash
from roleradar.schemas import AppSettingsOut
from roleradar.sync import orchestrator

PROVIDER_FIELDS = {"type": "local", "name": "p", "model": "main", "base_url": "http://x"}


def provider_row(**fields) -> Provider:
    return Provider(**{"type": "local", "name": "p", "model": "main", "is_active": True, **fields})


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
    await letter_runner.wait_idle()
    await db.dispose_engine()
    get_settings.cache_clear()


class ConfiguredProvider(RecordingProvider):
    """RecordingProvider that keeps the config it was built with so the model is observable."""

    def __init__(self, config: ProviderConfig):
        super().__init__()
        self.config = config


def test_task_model_falls_back_to_the_main_model_for_rank_and_writing():
    row = provider_row(rank_model=None, writing_model="", review_model=None)

    assert deps.task_model(row, "rank") == "main"
    assert deps.task_model(row, "writing") == "main"


def test_a_blank_review_model_disables_the_review():
    assert deps.task_model(provider_row(review_model=None), "review") is None
    assert deps.task_model(provider_row(review_model="  "), "review") is None
    assert deps.task_provider(provider_row(review_model=""), "review") is None


def test_task_models_win_over_the_main_model():
    row = provider_row(rank_model="fast", review_model="big", writing_model="prose")

    assert [deps.task_model(row, t) for t in ("rank", "review", "writing")] == ["fast", "big", "prose"]


def test_task_provider_swaps_only_the_model(monkeypatch):
    seen: list[ProviderConfig] = []
    monkeypatch.setattr(deps, "build_provider", lambda config: seen.append(config) or object())
    row = provider_row(rank_model="fast", concurrency=7, base_url="http://x")

    deps.task_provider(row, "rank")

    assert (seen[0].model, seen[0].concurrency, seen[0].base_url, seen[0].type) == (
        "fast",
        7,
        "http://x",
        "local",
    )


async def test_provider_api_round_trips_the_three_task_models(client):
    created = await client.post(
        "/api/providers", json={**PROVIDER_FIELDS, "rank_model": "fast", "review_model": "big"}
    )

    assert created.status_code == 201, created.text
    body = created.json()
    assert (body["rank_model"], body["review_model"], body["writing_model"]) == ("fast", "big", None)

    patched = await client.patch(
        f"/api/providers/{body['id']}", json={"writing_model": "prose", "review_model": None}
    )

    assert patched.status_code == 200, patched.text
    out = patched.json()
    assert (out["rank_model"], out["review_model"], out["writing_model"]) == ("fast", None, "prose")
    [listed] = (await client.get("/api/providers")).json()
    assert listed["writing_model"] == "prose"


async def test_existing_databases_gain_the_new_nullable_columns(engine_path):
    async with db.sessionmaker()() as s:
        for table, column in [
            ("providers", "rank_model"),
            ("providers", "review_model"),
            ("providers", "writing_model"),
            ("rankings", "reviewed_model"),
            ("rankings", "first_pass"),
        ]:
            await s.execute(text(f'ALTER TABLE "{table}" DROP COLUMN "{column}"'))
        await s.commit()

    await db.create_all()

    async with db.sessionmaker()() as s:
        providers = {r[1] for r in (await s.execute(text("PRAGMA table_info(providers)"))).all()}
        rankings = {r[1] for r in (await s.execute(text("PRAGMA table_info(rankings)"))).all()}
    assert {"rank_model", "review_model", "writing_model"} <= providers
    assert {"reviewed_model", "first_pass"} <= rankings


@pytest.fixture
async def engine_path(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLERADAR_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    db.init_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    await db.create_all()
    yield tmp_path
    await db.dispose_engine()
    get_settings.cache_clear()


async def seed_ranking(resume: Resume, job: Job, model: str, score: int, minutes: int = 0) -> None:
    from datetime import UTC, datetime, timedelta

    async with db.sessionmaker()() as s:
        s.add(
            Ranking(
                resume_id=resume.id,
                job_id=job.id,
                resume_hash=profile_hash(resume, AppSettingsOut().comp_baseline),
                job_hash=job.content_hash,
                provider="local",
                model=model,
                fit_score=score,
                verdict="Worth Applying",
                comp_reality_check="ok",
                why_it_fits_this_resume="fits",
                buzzword_decode=[],
                missing_or_watchouts=[],
                created_at=datetime.now(UTC) + timedelta(minutes=minutes),
            )
        )
        await s.commit()


async def test_job_list_prefers_the_ranking_from_the_rank_model(client):
    resume, job = await add_resume("A"), await add_job("scored")
    async with db.sessionmaker()() as s:
        s.add(provider_row(rank_model="fast"))
        await s.commit()
    await seed_ranking(resume, job, "fast", 70)
    await seed_ranking(resume, job, "main", 90, minutes=5)

    [row] = (await client.get(f"/api/resumes/{resume.id}/jobs")).json()["items"]

    assert (row["ranking"]["model"], row["ranking"]["fit_score"]) == ("fast", 70)


async def test_job_list_keeps_using_the_main_model_while_rank_model_is_blank(client):
    resume, job = await add_resume("A"), await add_job("scored")
    async with db.sessionmaker()() as s:
        s.add(provider_row())
        await s.commit()
    await seed_ranking(resume, job, "main", 70)
    await seed_ranking(resume, job, "fast", 90, minutes=5)

    [row] = (await client.get(f"/api/resumes/{resume.id}/jobs")).json()["items"]

    assert row["ranking"]["model"] == "main"


async def test_selection_treats_jobs_ranked_by_another_model_as_unranked(engine_path):
    resume, job = await add_resume("A"), await add_job("scored")
    await seed_ranking(resume, job, "main", 70)

    baseline = AppSettingsOut().comp_baseline
    async with db.sessionmaker()() as s:
        with_main = await orchestrator._jobs_needing_rank(s, resume, "local", "main", baseline, 10)
        with_fast = await orchestrator._jobs_needing_rank(s, resume, "local", "fast", baseline, 10)

    assert (with_main, [j.title for j in with_fast]) == ([], ["scored"])


async def test_sync_ranks_with_the_rank_model(engine_path, monkeypatch):
    await add_resume("A")
    await add_job("scored")
    async with db.sessionmaker()() as s:
        s.add(provider_row(rank_model="fast"))
        await s.commit()
    monkeypatch.setattr(orchestrator, "build_provider", ConfiguredProvider)
    progress = await _progress()

    from roleradar.schemas import SyncRequest

    await orchestrator._run(progress.run_id, SyncRequest(scrape=False, discover=False, rank=True))

    async with db.sessionmaker()() as s:
        models = {r.model for r in (await s.execute(select(Ranking))).scalars()}
    assert models == {"fast"}


async def test_single_rescore_uses_the_rank_model(client, monkeypatch):
    resume, job = await add_resume("A"), await add_job("scored")
    async with db.sessionmaker()() as s:
        s.add(provider_row(rank_model="fast"))
        await s.commit()
    monkeypatch.setattr(deps, "build_provider", ConfiguredProvider)

    resp = await client.post(f"/api/resumes/{resume.id}/jobs/{job.id}/rescore")

    assert resp.status_code == 200, resp.text
    assert resp.json()["ranking"]["model"] == "fast"


class LetterProvider(LLMProvider):
    def __init__(self, config: ProviderConfig):
        self.config = config

    async def test_connection(self):
        raise NotImplementedError

    async def run_agent(self, system, user, tools, max_steps=8):
        raise NotImplementedError

    async def complete_json(self, system, user, json_schema, web_search=False):
        return {"letter": f"written by {self.config.model}"}


async def test_cover_letters_use_the_writing_model(client, monkeypatch):
    resume = await add_resume("A")
    job = await add_job("scored")
    async with db.sessionmaker()() as s:
        s.add(provider_row(writing_model="prose"))
        await s.commit()
    monkeypatch.setattr(letter_runner, "build_provider", LetterProvider)

    resp = await client.post(f"/api/resumes/{resume.id}/jobs/{job.id}/cover-letter")
    assert resp.status_code in (200, 202), resp.text
    await letter_runner.wait_idle()

    async with db.sessionmaker()() as s:
        letter = (await s.execute(select(CoverLetter))).scalars().one()
    assert (letter.status, letter.body, letter.model) == ("ready", "written by prose", "prose")


def test_review_budget_setting_defaults_to_fifteen_and_rejects_negatives():
    assert AppSettingsOut().max_review_per_sync == 15
    with pytest.raises(ValueError):
        AppSettingsOut(max_review_per_sync=-1)
