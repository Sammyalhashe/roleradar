import asyncio

import httpx
import pytest
from sqlalchemy import func, select

from roleradar import db
from roleradar.ai.providers.base import LLMProvider, ProviderConfig
from roleradar.ai.providers.common import ProviderHTTPError, check_response
from roleradar.models import Job, Ranking, Resume, Verdict
from roleradar.ranking import (
    MAX_CONSECUTIVE_FAILURES,
    RankingAborted,
    RankingError,
    coerce_ranking,
    profile_hash,
    rank_job,
    rank_many,
)
from roleradar.ranking.prompt import MAX_RESUME_CHARS, RANKING_SCHEMA, SYSTEM_PROMPT, build_user_prompt
from roleradar.resumes import content_hash

TRADING_TEXT = "Built lock-free pub/sub in C++20/23 with std::atomic<T> and memory_order_acquire."
AI_TEXT = "Built Python feature stores and Spark pipelines for ML training data."


class FakeProvider(LLMProvider):
    """Scores by resume label so per-resume isolation is observable; counts LLM calls."""

    def __init__(self, concurrency: int = 4, model: str = "fake-model", fail_titles: tuple[str, ...] = ()):
        super().__init__(ProviderConfig(type="local", model=model, concurrency=concurrency))
        self.calls: list[tuple[str, str]] = []
        self.score_bump = 0
        self.fail_titles = fail_titles
        self.in_flight = self.max_in_flight = 0

    async def test_connection(self):
        raise NotImplementedError

    async def run_agent(self, system, user, tools, max_steps=8):
        raise NotImplementedError

    async def complete_json(self, system, user, json_schema):
        self.calls.append((system, user))
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        await asyncio.sleep(0.01)
        self.in_flight -= 1
        if any(f"Title: {t}" in user for t in self.fail_titles):
            raise RuntimeError("provider exploded")
        trading = '"Trading & Low-Latency"' in user
        return {
            "fit_score": (91 if trading else 38) + self.score_bump,
            "verdict": "strong target" if trading else "Stretch",
            "comp_reality_check": "Band caps at $220k, below the $250,000 baseline."
            if not trading
            else "Likely clears.",
            "comp_viability": 80 if trading else 0.2,
            "why_it_fits_this_resume": "Your lock-free std::atomic<T> work maps to their feed handler."
            if trading
            else "Your Spark pipelines are adjacent but this is a C++ role.",
            "buzzword_decode": {"fast-paced": "thin process, heavy pager"},
            "missing_or_watchouts": "5-day on-site",
        }


async def add_resume(session, label: str, text: str, tags: list[str]) -> Resume:
    resume = Resume(
        label=label,
        filename="r.txt",
        file_type="txt",
        file_path="/tmp/r.txt",
        extracted_text=text,
        content_hash=content_hash(text),
        track_tags=tags,
        standing_context="NYC; $250k all-cash",
    )
    session.add(resume)
    await session.commit()
    return resume


async def add_job(session, title: str = "Senior C++ Engineer", n: int = 1) -> Job:
    job = Job(
        company_name="Acme Trading",
        source="greenhouse",
        canonical_url=f"https://acme.dev/jobs/{n}",
        title=title,
        normalized_title=title.lower(),
        location="New York, NY",
        work_mode="onsite",
        description="<p>Greenfield, fast-paced team modernizing legacy stack. std::jthread a plus.</p>",
        content_hash=f"job-hash-{n}",
    )
    session.add(job)
    await session.commit()
    return job


async def count_rankings(session) -> int:
    return (await session.execute(select(func.count()).select_from(Ranking))).scalar_one()


@pytest.fixture
async def trading(db_session):
    return await add_resume(db_session, "Trading & Low-Latency", TRADING_TEXT, ["trading", "hft"])


async def test_rank_job_persists_validated_result(db_session, trading):
    job = await add_job(db_session)
    provider = FakeProvider()
    row = await rank_job(db_session, provider, trading, job, 250_000)

    assert (row.resume_id, row.job_id, row.provider, row.model) == (trading.id, job.id, "local", "fake-model")
    assert (row.resume_hash, row.job_hash) == (profile_hash(trading, 250_000), "job-hash-1")
    assert row.fit_score == 91 and row.verdict == Verdict.strong_target.value
    assert row.comp_viability == 0.8
    assert row.buzzword_decode == [{"phrase": "fast-paced", "meaning": "thin process, heavy pager"}]
    assert row.missing_or_watchouts == ["5-day on-site"]
    assert row.raw["fit_score"] == 91
    system, _ = provider.calls[0]
    assert system == SYSTEM_PROMPT
    assert await count_rankings(db_session) == 1


async def test_cache_hit_skips_llm(db_session, trading):
    job = await add_job(db_session)
    provider = FakeProvider()
    first = await rank_job(db_session, provider, trading, job, 250_000)
    second = await rank_job(db_session, provider, trading, job, 250_000)
    assert first.id == second.id and len(provider.calls) == 1


async def test_force_rescore_updates_row_in_place(db_session, trading):
    job = await add_job(db_session)
    provider = FakeProvider()
    first = await rank_job(db_session, provider, trading, job, 250_000)
    first_id, first_created = first.id, first.created_at
    provider.score_bump = 5
    forced = await rank_job(db_session, provider, trading, job, 250_000, force=True)
    assert forced.id == first_id and forced.fit_score == 96 and len(provider.calls) == 2
    assert forced.created_at >= first_created
    assert await count_rankings(db_session) == 1
    stored = (await db_session.execute(select(Ranking))).scalar_one()
    assert stored.fit_score == 96


async def test_changed_resume_hash_or_model_creates_new_row(db_session, trading):
    job = await add_job(db_session)
    provider = FakeProvider()
    original = await rank_job(db_session, provider, trading, job, 250_000)
    trading.extracted_text = TRADING_TEXT + " Also GCC internals."
    trading.content_hash = content_hash(trading.extracted_text)
    await db_session.commit()
    updated = await rank_job(db_session, provider, trading, job, 250_000)
    other_model = await rank_job(db_session, FakeProvider(model="other-model"), trading, job, 250_000)
    assert len({original.id, updated.id, other_model.id}) == 3
    assert updated.resume_hash == profile_hash(trading, 250_000) != original.resume_hash
    assert await count_rankings(db_session) == 3


async def test_score_isolation_between_labelled_resumes(db_session, trading):
    ai = await add_resume(db_session, "AI & Data Infra", AI_TEXT, ["ml-infra"])
    job = await add_job(db_session)
    provider = FakeProvider()

    a = await rank_job(db_session, provider, trading, job, 250_000)
    b = await rank_job(db_session, provider, ai, job, 250_000)

    assert a.id != b.id and len(provider.calls) == 2
    assert (a.resume_id, b.resume_id) == (trading.id, ai.id)
    assert (a.fit_score, b.fit_score) == (91, 38)
    assert (a.verdict, b.verdict) == (Verdict.strong_target.value, Verdict.stretch.value)
    assert "std::atomic<T>" in a.why_it_fits_this_resume and "Spark" not in a.why_it_fits_this_resume
    assert "Spark" in b.why_it_fits_this_resume and "std::atomic" not in b.why_it_fits_this_resume
    trading_prompt, ai_prompt = provider.calls[0][1], provider.calls[1][1]
    assert TRADING_TEXT in trading_prompt and AI_TEXT not in trading_prompt
    assert AI_TEXT in ai_prompt and TRADING_TEXT not in ai_prompt

    rows = (await db_session.execute(select(Ranking).where(Ranking.resume_id == ai.id))).scalars().all()
    assert [r.fit_score for r in rows] == [38]
    assert (await rank_job(db_session, provider, trading, job, 250_000)).fit_score == 91
    assert len(provider.calls) == 2


async def test_prompt_contains_resume_context_comp_and_job(db_session, trading):
    trading.extracted_text = TRADING_TEXT + " " + "x" * (MAX_RESUME_CHARS + 500)
    job = await add_job(db_session)
    prompt = build_user_prompt(trading, job, 250_000)
    for expected in [
        '"Trading & Low-Latency"',
        "trading, hft",
        "NYC; $250k all-cash",
        "$250,000 all-cash",
        "C++20/23",
        "Title: Senior C++ Engineer",
        "Company: Acme Trading",
        "Location: New York, NY",
        "Work mode: onsite",
        "Salary: not listed",
        "Greenfield, fast-paced team modernizing legacy stack. std::jthread a plus.",
    ]:
        assert expected in prompt, expected
    assert "<p>" not in prompt and "…[truncated]" in prompt
    job.salary_min, job.salary_max = 200_000, 250_000
    assert "Salary: $200,000 - $250,000" in build_user_prompt(trading, job, 250_000)
    for phrase in [
        "comp_reality_check",
        "illiquid",
        "buzzword_decode",
        "greenfield",
        "THIS resume",
        "5-day on-site",
    ]:
        assert phrase in SYSTEM_PROMPT
    assert set(RANKING_SCHEMA["required"]) >= {"fit_score", "verdict", "why_it_fits_this_resume"}


def test_v3_prompt_scores_skills_and_estimates_unlisted_pay():
    flat = " ".join(SYSTEM_PROMPT.split())
    for phrase in [
        "skills and experience match",
        "must not push fit_score below the skills match",
        "unlisted",
        "prop firms",
        "early startups",
        "neither assume the best case nor the worst case",
    ]:
        assert phrase in flat, phrase
    assert "never a reason to assume the best case" not in flat


def test_bumping_the_prompt_version_changes_the_profile_hash(trading, monkeypatch):
    from roleradar import ranking

    assert ranking.PROMPT_VERSION == "3"
    before = profile_hash(trading, 250_000)
    monkeypatch.setattr(ranking, "PROMPT_VERSION", "next")
    assert profile_hash(trading, 250_000) != before


@pytest.mark.parametrize(
    ("raw", "score", "verdict", "viability"),
    [
        (
            {"fit_score": "92/100", "verdict": "STRONG_TARGET", "comp_viability": "n/a"},
            92,
            Verdict.strong_target,
            None,
        ),
        (
            {"fit_score": 150, "verdict": "worth applying!", "comp_viability": 75},
            100,
            Verdict.worth_applying,
            0.75,
        ),
        ({"fit_score": -3.6, "verdict": "pass", "comp_viability": -1}, 0, Verdict.skip, 0.0),
        ({"fit_score": 64.6, "verdict": "???", "comp_viability": 0.5}, 65, Verdict.worth_applying, 0.5),
        ({"fit_score": 45, "verdict": "Stretch / Pivot"}, 45, Verdict.stretch, None),
    ],
)
def test_coerce_ranking_variants(raw, score, verdict, viability):
    base = {"comp_reality_check": "c", "why_it_fits_this_resume": "w"}
    result = coerce_ranking(base | raw)
    assert (result.fit_score, result.verdict) == (score, verdict)
    assert (
        result.comp_viability == pytest.approx(viability)
        if viability is not None
        else result.comp_viability is None
    )


def test_coerce_ranking_drops_malformed_lists_and_rejects_non_numeric_score():
    result = coerce_ranking(
        {
            "fit_score": 50,
            "verdict": "skip",
            "buzzword_decode": [{"phrase": "x"}, "bad", {"phrase": "a", "meaning": "b"}],
            "missing_or_watchouts": ["unlisted salary", "", 3],
        }
    )
    assert [b.phrase for b in result.buzzword_decode] == ["a"]
    assert result.missing_or_watchouts == ["unlisted salary", "3"]
    with pytest.raises(RankingError):
        coerce_ranking({"fit_score": "high", "verdict": "skip"})


async def test_provider_failure_raises_ranking_error(db_session, trading):
    job = await add_job(db_session, title="Doomed")
    with pytest.raises(RankingError, match="provider exploded"):
        await rank_job(db_session, FakeProvider(fail_titles=("Doomed",)), trading, job, 250_000)
    assert await count_rankings(db_session) == 0


async def test_rank_many_bounded_concurrency_and_progress(db_session, trading):
    jobs = [await add_job(db_session, title=f"Engineer {n}", n=n) for n in range(5)]
    jobs.append(await add_job(db_session, title="Doomed", n=99))
    provider = FakeProvider(concurrency=2, fail_titles=("Doomed",))
    progress: list[tuple[bool, int, str | None]] = []

    async def on_progress(ok: bool, job: Job, error: str | None) -> None:
        progress.append((ok, job.id, error))

    rows = await rank_many(db.sessionmaker(), provider, trading, jobs, 250_000, on_progress)

    assert len(rows) == 5 and all(isinstance(r, Ranking) for r in rows)
    assert provider.max_in_flight == 2
    assert sorted(p[1] for p in progress) == sorted(j.id for j in jobs)
    [failure] = [p for p in progress if not p[0]]
    assert failure[1] == jobs[-1].id and "provider exploded" in failure[2]
    assert await count_rankings(db_session) == 5

    again = await rank_many(db.sessionmaker(), provider, trading, jobs[:5], 250_000)
    assert len(again) == 5 and len(provider.calls) == 6


def _result(verdict: str, score: int, viability):
    return coerce_ranking(
        {"fit_score": score, "verdict": verdict, "comp_viability": viability, "comp_reality_check": "x"}
    )


@pytest.mark.parametrize("verdict", ["Strong Target", "Worth Applying"])
def test_low_comp_viability_caps_verdict_and_score(verdict):
    result = _result(verdict, 80, 0.1)

    assert (result.verdict, result.fit_score) == (Verdict.stretch, 65)


@pytest.mark.parametrize("viability", [None, 0.8, 0.3])
def test_unknown_or_adequate_viability_is_left_alone(viability):
    result = _result("Worth Applying", 80, viability)

    assert (result.verdict, result.fit_score) == (Verdict.worth_applying, 80)


def test_comp_cap_never_raises_a_skip_or_a_lower_score():
    skip = _result("Skip", 20, 0.0)
    stretch = _result("Stretch / Pivot", 50, 0.1)

    assert (skip.verdict, skip.fit_score) == (Verdict.skip, 20)
    assert (stretch.verdict, stretch.fit_score) == (Verdict.stretch, 50)


def test_verdict_cap_is_logged_with_context(caplog):
    with caplog.at_level("INFO", logger="roleradar.ranking"):
        coerce_ranking(
            {"fit_score": 80, "verdict": "Worth Applying", "comp_viability": 0.12}, context="job=7 resume=2"
        )

    assert (
        "verdict capped job=7 resume=2: Worth Applying/80 -> Stretch / Pivot/65 (comp_viability=0.12)"
        in caplog.text
    )


async def test_rank_failure_logs_one_warning_with_identifiers(db_session, trading, caplog):
    job = await add_job(db_session, title="Exploding Role")
    provider = FakeProvider(fail_titles=("Exploding Role",))

    with caplog.at_level("WARNING", logger="roleradar.ranking"):
        await rank_many(db.sessionmaker(), provider, trading, [job], 250_000)

    [record] = [r for r in caplog.records if r.levelname == "WARNING"]
    message = record.getMessage()
    for expected in (
        f"resume_id={trading.id}",
        f"job_id={job.id}",
        "Acme Trading",
        "Exploding Role",
        "local",
        "fake-model",
        "RankingError: RuntimeError: provider exploded",
    ):
        assert expected in message


def http_error(status: int, text: str) -> ProviderHTTPError:
    with pytest.raises(ProviderHTTPError) as caught:
        check_response(httpx.Response(status, text=text))
    return caught.value


class ScriptedProvider(FakeProvider):
    """Succeeds like FakeProvider unless `failure_for(call_number)` returns an exception to raise."""

    def __init__(self, failure_for, concurrency: int = 1):
        super().__init__(concurrency=concurrency)
        self.failure_for = failure_for

    async def complete_json(self, system, user, json_schema):
        number = len(self.calls) + 1
        failure = self.failure_for(number)
        if failure is not None:
            self.calls.append((system, user))
            await asyncio.sleep(0.01)
            raise failure
        return await super().complete_json(system, user, json_schema)


async def test_out_of_credit_stops_the_run_after_a_handful_of_calls(db_session, trading):
    jobs = [await add_job(db_session, title=f"Engineer {n}", n=n) for n in range(50)]
    out_of_credit = http_error(402, '{"error":"Insufficient USD or Diem balance to complete request"}')
    provider = ScriptedProvider(lambda n: out_of_credit if n >= 3 else None, concurrency=2)
    reported: list[bool] = []

    async def on_progress(ok: bool, job: Job, error: str | None) -> None:
        reported.append(ok)

    with pytest.raises(RankingAborted, match="insufficient balance"):
        await rank_many(db.sessionmaker(), provider, trading, jobs, 250_000, on_progress)

    assert len(provider.calls) <= 4
    assert len(reported) == len(provider.calls)
    assert await count_rankings(db_session) >= 2


async def test_consecutive_failures_abort_but_a_success_resets_the_streak(db_session, trading):
    jobs = [await add_job(db_session, title=f"Engineer {n}", n=n) for n in range(50)]
    server_error = http_error(500, "boom")
    streak = MAX_CONSECUTIVE_FAILURES - 1
    flaky = ScriptedProvider(lambda n: server_error if n % (streak + 1) != 0 else None)
    assert len(await rank_many(db.sessionmaker(), flaky, trading, jobs[:30], 250_000)) == 3

    broken = ScriptedProvider(lambda n: server_error)
    with pytest.raises(RankingAborted, match=f"{MAX_CONSECUTIVE_FAILURES} consecutive"):
        await rank_many(db.sessionmaker(), broken, trading, jobs[30:], 250_000)

    assert len(broken.calls) == MAX_CONSECUTIVE_FAILURES
