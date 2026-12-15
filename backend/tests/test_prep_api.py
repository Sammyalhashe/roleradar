import json

import httpx
import pytest
import respx
from sqlalchemy import update

from roleradar import db, ranking
from roleradar.ai.providers import AgentResult, LLMProvider, ProviderConfig
from roleradar.ai.providers.common import ProviderFatalError, ProviderHTTPError, check_response
from roleradar.config import get_settings
from roleradar.models import InterviewPrep, Job, Provider, Resume
from roleradar.prep import generate, runner
from roleradar.schemas import AppSettingsOut

LIQUIDSLR = "https://raw.example/liquidslr"
SNEHASISHROY = "https://raw.example/snehasishroy"

AGENT_QUESTIONS = {
    "questions": [
        {
            "question": "Design a low-latency order book",
            "kind": "system_design",
            "source_url": "https://leetcode.com/discuss/interview-experience/1",
            "source_title": "Acme onsite",
        },
        {"question": "Invented question", "kind": "coding", "source_url": ""},
        {
            "question": "Explain std::memory_order_acquire",
            "kind": "weird",
            "source_url": "https://blog.example/x",
        },
        {
            "question": "design a low-latency order book",
            "kind": "coding",
            "source_url": "https://reddit.com/r/x",
        },
    ]
}


class PrepProvider(LLMProvider):
    def __init__(self):
        self.config = ProviderConfig(type="openai", model="m", web_search=True)
        self.calls: list[str] = []

    async def test_connection(self):
        raise NotImplementedError

    async def complete_json(self, system, user, json_schema):
        if "interview concept checklist" in system:
            self.calls.append("concepts")
            return {
                "concepts": [
                    {
                        "concept": "Lock-free queues",
                        "why": "Posting mentions low latency",
                        "priority": "useful",
                    },
                    {"concept": "C++ memory model", "why": "Atomics in the posting", "priority": "core"},
                ]
            }
        if "interview focus coach" in system:
            self.calls.append("focus")
            assert "No Rust" in user
            return {"focus": [{"concept": "C++ memory model", "why": "No Rust", "action": "Drill orderings"}]}
        raise AssertionError(f"unexpected prompt: {system[:60]}")

    async def run_agent(self, system, user, tools, max_steps=8):
        assert "interview question researcher" in system
        self.calls.append("questions")
        return AgentResult(
            text=json.dumps(AGENT_QUESTIONS),
            tool_calls=[],
            citations=["https://leetcode.com/discuss/interview-experience/1", "https://www.reddit.com/r/x"],
        )


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLERADAR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ROLERADAR_LEETCODE_LIQUIDSLR_BASE", LIQUIDSLR)
    monkeypatch.setenv("ROLERADAR_LEETCODE_SNEHASISHROY_BASE", SNEHASISHROY)
    get_settings.cache_clear()
    db.init_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    await db.create_all()
    from roleradar.main import create_app

    app = create_app(frontend_dist=tmp_path / "no-dist")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c
    await runner.wait_idle()
    await db.dispose_engine()
    get_settings.cache_clear()


@pytest.fixture
def provider(monkeypatch):
    fake = PrepProvider()
    monkeypatch.setattr(runner, "build_provider", lambda config: fake)
    return fake


@pytest.fixture
def datasets():
    with respx.mock(assert_all_called=False) as web:
        web.get(f"{LIQUIDSLR}/Acme/5.%20All.csv").respond(
            200,
            text="Difficulty,Title,Frequency,Acceptance Rate,Link,Topics\n"
            'MEDIUM,LRU Cache,88.0,0.4,https://leetcode.com/problems/lru-cache,"Design, Hash Table"\n',
        )
        web.get(url__startswith=LIQUIDSLR).respond(404)
        web.get(url__startswith=SNEHASISHROY).respond(404)
        yield web


async def _setup(web_search: bool = True, with_provider: bool = True) -> tuple[int, int]:
    async with db.sessionmaker()() as s:
        resume = Resume(
            label="Systems",
            filename="r.md",
            file_type="md",
            file_path="/dev/null",
            extracted_text="C++ systems engineer",
            content_hash="r",
        )
        job = Job(
            company_name="Acme",
            source="greenhouse",
            canonical_url="https://acme.example/jobs/1",
            title="Low-latency C++ Engineer",
            normalized_title="low-latency c++ engineer",
            description="Lock-free, atomics, kernel bypass.",
            content_hash="job-v1",
        )
        s.add_all([resume, job])
        if with_provider:
            s.add(Provider(type="openai", name="OA", model="m", web_search=web_search, is_active=True))
        await s.commit()
        return resume.id, job.id


async def _rank(resume_id: int, job_id: int) -> None:
    class Ranker:
        config = ProviderConfig(type="openai", model="m")

        async def complete_json(self, system, user, schema):
            return {
                "fit_score": 60,
                "verdict": "Worth Applying",
                "comp_reality_check": "ok",
                "why_it_fits_this_resume": "fits",
                "buzzword_decode": [],
                "missing_or_watchouts": ["No Rust"],
            }

    async with db.sessionmaker()() as s:
        await ranking.rank_job(s, Ranker(), await s.get(Resume, resume_id), await s.get(Job, job_id), 200_000)


def _path(resume_id: int, job_id: int) -> str:
    return f"/api/resumes/{resume_id}/jobs/{job_id}/prep"


async def test_prepare_builds_all_sections_in_background(client, provider, datasets):
    resume_id, job_id = await _setup()
    await _rank(resume_id, job_id)
    assert (await client.get(_path(resume_id, job_id))).json() is None

    started = await client.post(_path(resume_id, job_id))
    assert started.status_code == 202
    assert started.json()["status"] == "pending"
    await runner.wait_idle()
    pack = (await client.get(_path(resume_id, job_id))).json()

    assert pack["status"] == "ready", pack
    assert [p["title"] for p in pack["leetcode"]] == ["LRU Cache"]
    assert [c["concept"] for c in pack["concepts"]] == ["C++ memory model", "Lock-free queues"]
    questions = {q["question"]: q for q in pack["questions"]}
    assert set(questions) == {"Design a low-latency order book", "Explain std::memory_order_acquire"}
    assert questions["Design a low-latency order book"]["unverified"] is False
    assert questions["Explain std::memory_order_acquire"] | {"source_title": None} == {
        "question": "Explain std::memory_order_acquire",
        "kind": "domain",
        "source_url": "https://blog.example/x",
        "source_title": None,
        "unverified": True,
    }
    assert pack["focus"] == [{"concept": "C++ memory model", "why": "No Rust", "action": "Drill orderings"}]
    assert pack["stale"] is False and pack["focus_stale"] is False
    assert set(pack["leetcode_credits"]) == {"liquidslr", "snehasishroy"}


async def test_without_web_search_questions_are_skipped_with_a_note(client, provider, datasets):
    resume_id, job_id = await _setup(web_search=False)
    await client.post(_path(resume_id, job_id))
    await runner.wait_idle()
    pack = (await client.get(_path(resume_id, job_id))).json()
    assert pack["status"] == "ready"
    assert pack["questions"] == [] and pack["concepts"]
    assert any("web search" in note.lower() for note in pack["notes"])
    assert "questions" not in provider.calls


async def test_search_finding_no_sourced_questions_leaves_a_note(client, provider, datasets, monkeypatch):
    monkeypatch.setitem(AGENT_QUESTIONS, "questions", [])
    resume_id, job_id = await _setup()
    await client.post(_path(resume_id, job_id))
    await runner.wait_idle()
    pack = (await client.get(_path(resume_id, job_id))).json()
    assert pack["status"] == "ready" and pack["questions"] == []
    assert any("No reported interview questions" in note for note in pack["notes"])


async def test_without_provider_only_leetcode_is_built(client, datasets):
    resume_id, job_id = await _setup(with_provider=False)
    await client.post(_path(resume_id, job_id))
    await runner.wait_idle()
    pack = (await client.get(_path(resume_id, job_id))).json()
    assert pack["status"] == "ready"
    assert pack["leetcode"] and pack["concepts"] == [] and pack["focus"] is None
    assert any("No active AI provider" in note for note in pack["notes"])


async def test_pending_pack_is_not_started_twice_and_ready_needs_force(client, provider, datasets):
    resume_id, job_id = await _setup()
    first, second = await client.post(_path(resume_id, job_id)), await client.post(_path(resume_id, job_id))
    assert first.json()["id"] == second.json()["id"]
    await runner.wait_idle()
    assert provider.calls.count("concepts") == 1

    await client.post(_path(resume_id, job_id))
    await runner.wait_idle()
    assert provider.calls.count("concepts") == 1
    forced = await client.post(_path(resume_id, job_id), params={"force": True})
    assert forced.json()["status"] == "pending"
    await runner.wait_idle()
    assert provider.calls.count("concepts") == 2


async def test_pack_goes_stale_when_the_job_changes(client, provider, datasets):
    resume_id, job_id = await _setup()
    await client.post(_path(resume_id, job_id))
    await runner.wait_idle()
    async with db.sessionmaker()() as s:
        await s.execute(update(Job).where(Job.id == job_id).values(content_hash="job-v2"))
        await s.commit()
    assert (await client.get(_path(resume_id, job_id))).json()["stale"] is True


async def test_focus_requires_a_ranking_then_builds_for_that_resume(client, provider, datasets):
    resume_id, job_id = await _setup()
    assert (await client.post(f"{_path(resume_id, job_id)}/focus")).status_code == 409
    await client.post(_path(resume_id, job_id))
    await runner.wait_idle()
    assert (await client.get(_path(resume_id, job_id))).json()["focus"] is None

    missing = await client.post(f"{_path(resume_id, job_id)}/focus")
    assert missing.status_code == 409 and "Rank this job" in missing.json()["detail"]
    await _rank(resume_id, job_id)
    built = await client.post(f"{_path(resume_id, job_id)}/focus")
    assert built.status_code == 200
    assert built.json()["focus"][0]["action"] == "Drill orderings"


async def test_startup_marks_interrupted_packs_failed(client, provider, datasets):
    resume_id, job_id = await _setup()
    async with db.sessionmaker()() as s:
        s.add(InterviewPrep(job_id=job_id, status="pending"))
        await s.commit()
    await runner.recover_interrupted()
    pack = (await client.get(_path(resume_id, job_id))).json()
    assert pack["status"] == "failed" and "restart" in pack["error"]


async def test_unknown_resume_or_job_is_404(client):
    assert (await client.get(_path(1, 999))).status_code == 404


class QuestionFallbackProvider(PrepProvider):
    def __init__(self):
        super().__init__()
        self.search_flags: list[bool] = []

    async def complete_json(self, system, user, json_schema, web_search=False):
        self.search_flags.append(web_search)
        return AGENT_QUESTIONS

    async def run_agent(self, system, user, tools, max_steps=8):
        return AgentResult(text="prose notes", citations=["https://www.reddit.com/r/x"])


async def test_question_fallback_conversion_may_search():
    provider = QuestionFallbackProvider()
    job = Job(company_name="Acme", title="Eng", description="d")
    async with httpx.AsyncClient() as client:
        await generate._questions(provider, job, AppSettingsOut(), client)
    assert provider.search_flags == [True]


class OutOfCreditProvider(PrepProvider):
    def __init__(self):
        super().__init__()
        with pytest.raises(ProviderHTTPError) as caught:
            check_response(httpx.Response(402, text="Insufficient balance"))
        self.failure = caught.value

    async def complete_json(self, system, user, json_schema, web_search=False):
        raise self.failure

    async def run_agent(self, system, user, tools, max_steps=8):
        raise self.failure


async def test_out_of_credit_is_reported_once_across_prep_sections(monkeypatch):
    async def no_lists(client, company):
        return []

    monkeypatch.setattr(generate, "company_problems", no_lists)
    provider = OutOfCreditProvider()
    assert isinstance(provider.failure, ProviderFatalError)
    row = Provider(type="openai", name="OA", model="m", web_search=True, is_active=True)

    async with httpx.AsyncClient() as client:
        pack = await generate.build_pack(
            Job(company_name="Acme", title="Eng", description="d"), provider, row, AppSettingsOut(), client
        )

    failures = [n for n in pack.notes if "insufficient balance" in n]
    assert len(failures) == 1


async def test_download_is_404_until_the_pack_is_ready(client, provider, datasets):
    resume_id, job_id = await _setup()
    assert (await client.get(f"{_path(resume_id, job_id)}/download")).status_code == 404
    async with db.sessionmaker()() as s:
        s.add(InterviewPrep(job_id=job_id, status="pending", job_hash="job-v1"))
        await s.commit()
    assert (await client.get(f"{_path(resume_id, job_id)}/download")).status_code == 404


async def test_download_returns_the_pack_as_a_named_pdf(client, provider, datasets):
    resume_id, job_id = await _setup()
    await client.post(_path(resume_id, job_id))
    await runner.wait_idle()
    resp = await client.get(f"{_path(resume_id, job_id)}/download")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    disposition = resp.headers["content-disposition"]
    assert disposition.startswith("attachment")
    assert "Interview Prep - Acme - Low-latency C++ Engineer.pdf" in disposition
    assert resp.content[:4] == b"%PDF"


async def test_download_of_unknown_resume_or_job_is_404(client):
    assert (await client.get(f"{_path(999, 999)}/download")).status_code == 404
