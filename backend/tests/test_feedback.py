import hashlib
import json
import re
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from roleradar import db
from roleradar.ai.providers.base import LLMProvider, ProviderConfig
from roleradar.api import deps
from roleradar.config import get_settings
from roleradar.models import Job, JobStatus, Provider, Ranking, Resume
from roleradar.ranking import PROMPT_VERSION, profile_hash
from roleradar.ranking.preferences import (
    MAX_PREFERENCES_CHARS,
    PreferencesError,
    RatedJob,
    distill_preferences,
    refresh_preferences,
)
from roleradar.ranking.prompt import SYSTEM_PROMPT, build_user_prompt


class DistillProvider(LLMProvider):
    def __init__(self, reply=None, fail: bool = False):
        super().__init__(ProviderConfig(type="local", model="m", concurrency=1))
        self.reply = {"preferences": "- Likes small trading teams"} if reply is None else reply
        self.fail = fail
        self.calls: list[tuple[str, str, dict]] = []

    async def test_connection(self):
        raise NotImplementedError

    async def run_agent(self, system, user, tools, max_steps=8):
        raise NotImplementedError

    async def complete_json(self, system, user, json_schema, web_search=False):
        self.calls.append((system, user, json_schema))
        if self.fail:
            raise RuntimeError("provider exploded")
        return self.reply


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


async def add_resume(label: str = "Trading", **fields) -> int:
    async with db.sessionmaker()() as s:
        resume = Resume(
            label=label,
            filename="r.md",
            file_type="md",
            file_path="/dev/null",
            extracted_text=f"text {label}",
            content_hash=hashlib.sha256(label.encode()).hexdigest(),
            track_tags=["c++"],
            standing_context="NYC",
            **fields,
        )
        s.add(resume)
        await s.commit()
        return resume.id


async def add_job(title: str = "C++ Engineer", company: str = "Acme") -> int:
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
            prefilter_passed=True,
        )
        s.add(job)
        await s.commit()
        return job.id


def feedback_url(resume_id: int, job_id: int) -> str:
    return f"/api/resumes/{resume_id}/jobs/{job_id}/feedback"


async def rate(client, resume_id: int, job_id: int, rating: str | None, comment: str | None = None):
    return await client.put(feedback_url(resume_id, job_id), json={"rating": rating, "comment": comment})


async def test_feedback_round_trips_through_the_job_detail_and_list(client):
    resume_id, job_id = await add_resume(), await add_job()

    resp = await rate(client, resume_id, job_id, "down", "Pure sales role")

    assert resp.status_code == 200, resp.text
    assert (resp.json()["feedback"], resp.json()["feedback_note"]) == ("down", "Pure sales role")
    detail = (await client.get(f"/api/resumes/{resume_id}/jobs/{job_id}")).json()
    assert (detail["feedback"], detail["feedback_note"]) == ("down", "Pure sales role")
    [row] = (await client.get(f"/api/resumes/{resume_id}/jobs")).json()["items"]
    assert row["feedback"] == "down"


async def test_unrated_jobs_report_no_feedback(client):
    resume_id, job_id = await add_resume(), await add_job()
    detail = (await client.get(f"/api/resumes/{resume_id}/jobs/{job_id}")).json()
    assert (detail["feedback"], detail["feedback_note"]) == (None, None)


async def test_clearing_a_rating_removes_the_comment_too(client):
    resume_id, job_id = await add_resume(), await add_job()
    await rate(client, resume_id, job_id, "up", "Great team")

    resp = await rate(client, resume_id, job_id, None, "ignored")

    assert (resp.json()["feedback"], resp.json()["feedback_note"]) == (None, None)
    async with db.sessionmaker()() as s:
        row = await s.get(JobStatus, (resume_id, job_id))
    assert (row.feedback, row.feedback_note, row.feedback_at) == (None, None, None)


async def test_rating_leaves_the_workflow_status_alone_and_vice_versa(client):
    resume_id, job_id = await add_resume(), await add_job()
    await client.put(f"/api/resumes/{resume_id}/jobs/{job_id}/status", json={"status": "saved"})

    rated = (await rate(client, resume_id, job_id, "down")).json()
    assert (rated["status"], rated["feedback"]) == ("saved", "down")

    after_status = (
        await client.put(f"/api/resumes/{resume_id}/jobs/{job_id}/status", json={"status": "dismissed"})
    ).json()
    assert (after_status["status"], after_status["feedback"]) == ("dismissed", "down")


async def test_rating_an_unreviewed_job_does_not_change_its_status(client):
    resume_id, job_id = await add_resume(), await add_job()
    assert (await rate(client, resume_id, job_id, "up")).json()["status"] == "unreviewed"


async def test_feedback_is_per_resume(client):
    a, b, job_id = await add_resume("A"), await add_resume("B"), await add_job()
    await rate(client, a, job_id, "up")
    assert (await client.get(f"/api/resumes/{b}/jobs/{job_id}")).json()["feedback"] is None


async def test_feedback_rejects_unknown_rating_and_missing_targets(client):
    resume_id, job_id = await add_resume(), await add_job()
    assert (await rate(client, resume_id, job_id, "meh")).status_code == 422
    assert (await rate(client, resume_id, 999, "up")).status_code == 404
    assert (await rate(client, 999, job_id, "up")).status_code == 404
    too_long = await rate(client, resume_id, job_id, "up", "x" * 501)
    assert too_long.status_code == 422


async def test_resume_out_exposes_preferences_and_counts_unprocessed_ratings(client):
    resume_id, job_id = await add_resume(), await add_job()
    out = (await client.get(f"/api/resumes/{resume_id}")).json()
    assert (out["learned_preferences"], out["preferences_updated_at"], out["feedback_count"]) == ("", None, 0)

    await rate(client, resume_id, job_id, "up")
    assert (await client.get(f"/api/resumes/{resume_id}")).json()["feedback_count"] == 1

    await rate(client, resume_id, job_id, None)
    assert (await client.get(f"/api/resumes/{resume_id}")).json()["feedback_count"] == 0


async def test_learned_preferences_are_editable_through_the_resume_patch(client):
    resume_id = await add_resume()
    resp = await client.patch(f"/api/resumes/{resume_id}", json={"learned_preferences": "- No sales roles"})
    assert resp.json()["learned_preferences"] == "- No sales roles"


async def test_resumes_created_before_the_column_existed_serialize_an_empty_note(client):
    resume_id = await add_resume()
    async with db.sessionmaker()() as s:
        (await s.get(Resume, resume_id)).learned_preferences = None
        await s.commit()
    assert (await client.get(f"/api/resumes/{resume_id}")).json()["learned_preferences"] == ""


async def test_refresh_without_an_active_provider_is_a_409(client):
    resume_id = await add_resume()
    resp = await client.post(f"/api/resumes/{resume_id}/preferences/refresh")
    assert resp.status_code == 409


async def test_refresh_distills_now_and_clears_the_pending_count(client, monkeypatch):
    resume_id, job_id = await add_resume(), await add_job()
    await rate(client, resume_id, job_id, "down", "Pure sales role")
    async with db.sessionmaker()() as s:
        s.add(Provider(type="local", name="p", model="m", base_url="http://x", is_active=True))
        await s.commit()
    provider = DistillProvider({"preferences": "- Avoid sales-engineering roles"})
    monkeypatch.setattr(deps, "build_provider", lambda config: provider)

    resp = await client.post(f"/api/resumes/{resume_id}/preferences/refresh")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["learned_preferences"] == "- Avoid sales-engineering roles"
    assert body["preferences_updated_at"] is not None and body["feedback_count"] == 0
    assert len(provider.calls) == 1


async def test_refresh_reports_a_provider_failure_and_keeps_the_note(client, monkeypatch):
    resume_id, job_id = await add_resume(learned_preferences="- Keep me"), await add_job()
    await rate(client, resume_id, job_id, "down")
    async with db.sessionmaker()() as s:
        s.add(Provider(type="local", name="p", model="m", base_url="http://x", is_active=True))
        await s.commit()
    monkeypatch.setattr(deps, "build_provider", lambda config: DistillProvider(fail=True))

    resp = await client.post(f"/api/resumes/{resume_id}/preferences/refresh")

    assert resp.status_code == 502
    assert (await client.get(f"/api/resumes/{resume_id}")).json()["learned_preferences"] == "- Keep me"


def make_resume(**fields) -> Resume:
    return Resume(
        label="Trading",
        filename="r.md",
        file_type="md",
        file_path="/dev/null",
        extracted_text="text",
        content_hash="h",
        track_tags=["b", "a"],
        standing_context="NYC",
        **fields,
    )


def test_profile_hash_is_unchanged_while_the_note_is_empty():
    legacy = hashlib.sha256(
        json.dumps([PROMPT_VERSION, "text", "Trading", ["a", "b"], "NYC", 250_000]).encode()
    ).hexdigest()
    for empty in ("", None, "  \n"):
        assert profile_hash(make_resume(learned_preferences=empty), 250_000) == legacy


def test_profile_hash_changes_with_the_note():
    empty = profile_hash(make_resume(), 250_000)
    one = profile_hash(make_resume(learned_preferences="- No sales"), 250_000)
    two = profile_hash(make_resume(learned_preferences="- No sales\n- Likes infra"), 250_000)
    assert len({empty, one, two}) == 3


def make_job() -> Job:
    return Job(
        company_name="Acme",
        source="greenhouse",
        canonical_url="https://x/1",
        title="C++ Engineer",
        normalized_title="c++ engineer",
        location="NYC",
        work_mode="hybrid",
        description="Build things.",
    )


def test_prompt_includes_learned_preferences_only_when_set():
    header = (
        "Learned preferences (from the user's feedback on other jobs; weigh them in fit_score and verdict):"
    )
    without = build_user_prompt(make_resume(), make_job(), 250_000)
    blank = build_user_prompt(make_resume(learned_preferences="  "), make_job(), 250_000)
    with_note = build_user_prompt(make_resume(learned_preferences="- No sales roles"), make_job(), 250_000)

    assert header not in without and header not in blank
    assert f"{header}\n- No sales roles" in with_note
    assert with_note.index("Standing context") < with_note.index(header) < with_note.index("### Resume text")


def test_system_prompt_keeps_location_and_pay_rules_above_learned_preferences():
    flat = " ".join(SYSTEM_PROMPT.split())
    assert "Learned preferences adjust fit_score and the verdict within the location and pay rules" in flat
    assert "never override them" in flat


def rated(**fields) -> RatedJob:
    defaults = {
        "title": "Sales Engineer",
        "company": "Acme",
        "location": "NYC",
        "work_mode": "hybrid",
        "salary": "not listed",
        "rating": "down",
        "comment": "Pure sales role",
        "ai_verdict": "Strong Target",
        "ai_score": 88,
    }
    return RatedJob(**{**defaults, **fields})


async def test_distill_prompt_carries_ratings_comments_ai_verdicts_and_the_current_note():
    provider = DistillProvider()
    resume = make_resume(learned_preferences="- I want infra roles")

    result = await distill_preferences(provider, resume, [rated(), rated(title="Quant Dev", rating="up")])

    assert result == "- Likes small trading teams"
    [(system, user, schema)] = provider.calls
    for expected in [
        "- I want infra roles",
        "Sales Engineer",
        "Acme",
        "Pure sales role",
        "down",
        "Strong Target",
        "88",
        "Quant Dev",
        "up",
    ]:
        assert expected in user, expected
    assert "8" in system and "Keep statements" in system
    assert list(schema["properties"]) == ["preferences"]


async def test_distill_result_is_capped_in_code():
    provider = DistillProvider({"preferences": "- " + "x" * 5000})
    result = await distill_preferences(provider, make_resume(), [rated()])
    assert len(result) <= MAX_PREFERENCES_CHARS


async def test_distill_accepts_a_list_of_bullets():
    provider = DistillProvider({"preferences": ["Likes infra", "- Avoids sales"]})
    assert await distill_preferences(provider, make_resume(), [rated()]) == "- Likes infra\n- Avoids sales"


@pytest.mark.parametrize("reply", [{}, {"preferences": ""}, {"preferences": 7}])
async def test_distill_rejects_an_unusable_reply(reply):
    with pytest.raises(PreferencesError):
        await distill_preferences(DistillProvider(reply), make_resume(), [rated()])


async def test_distill_wraps_a_provider_failure():
    with pytest.raises(PreferencesError, match="provider exploded"):
        await distill_preferences(DistillProvider(fail=True), make_resume(), [rated()])


async def test_refresh_preferences_keeps_the_old_note_when_the_provider_fails(db_session):
    db_session.add(make_resume(learned_preferences="- Keep me"))
    await db_session.commit()
    resume = (await db_session.execute(select(Resume))).scalars().one()
    job_id = await _seed_rated_job(db_session, resume.id)
    assert job_id

    with pytest.raises(PreferencesError):
        await refresh_preferences(db_session, DistillProvider(fail=True), resume)

    await db_session.refresh(resume)
    assert (resume.learned_preferences, resume.preferences_updated_at) == ("- Keep me", None)


async def test_refresh_preferences_feeds_the_latest_forty_ratings_with_the_ai_verdict(db_session):
    db_session.add(make_resume())
    await db_session.commit()
    resume = (await db_session.execute(select(Resume))).scalars().one()
    now = datetime.now(UTC)
    for n in range(45):
        job = Job(
            company_name=f"Co{n}",
            source="greenhouse",
            canonical_url=f"https://x/{n}",
            title=f"Role{n:02}",
            normalized_title=f"role{n:02}",
            location="NYC",
            work_mode="hybrid",
            description="d",
            content_hash=f"h{n}",
        )
        db_session.add(job)
        await db_session.flush()
        db_session.add(
            JobStatus(
                resume_id=resume.id,
                job_id=job.id,
                feedback="up" if n % 2 else "down",
                feedback_note=f"why{n:02}",
                feedback_at=now + timedelta(seconds=n),
            )
        )
        db_session.add(
            Ranking(
                resume_id=resume.id,
                job_id=job.id,
                resume_hash="r",
                job_hash=f"h{n}",
                provider="local",
                model="m",
                fit_score=50 + n,
                verdict="Worth Applying",
            )
        )
    await db_session.commit()
    provider = DistillProvider()

    await refresh_preferences(db_session, provider, resume)

    [(_, user, _)] = provider.calls
    assert "Role44" in user and "Role05" in user and "Role04" not in user
    assert len(re.findall(r"why\d\d", user)) == 40
    assert "Worth Applying" in user and "score 94" in user
    assert resume.learned_preferences == "- Likes small trading teams"
    assert resume.preferences_updated_at is not None


async def _seed_rated_job(session, resume_id: int) -> int:
    job = Job(
        company_name="Acme",
        source="greenhouse",
        canonical_url="https://x/1",
        title="C++ Engineer",
        normalized_title="c++ engineer",
        location="NYC",
        work_mode="hybrid",
        description="d",
        content_hash="h1",
    )
    session.add(job)
    await session.flush()
    session.add(
        JobStatus(
            resume_id=resume_id,
            job_id=job.id,
            feedback="down",
            feedback_note="no",
            feedback_at=datetime.now(UTC),
        )
    )
    await session.commit()
    return job.id
