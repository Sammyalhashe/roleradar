import json

import httpx
import pytest
from sqlalchemy import select

from roleradar import db
from roleradar.ai.providers import AgentResult, LLMProvider, ProviderConfig
from roleradar.api import contacts as contacts_api
from roleradar.config import get_settings
from roleradar.contacts import generate, runner
from roleradar.models import Job, JobContacts, Provider, Resume

AGENT_CONTACTS = {
    "contacts": [
        {
            "name": "Dana Lee",
            "title": "Engineering Manager, Trading",
            "role": "hiring_manager",
            "profile_url": "https://www.linkedin.com/in/dana-lee",
            "source_url": "https://acme.example/team",
            "confidence": "high",
            "why": "Leads the trading platform team",
        },
        {"name": "No Source", "title": "VP", "role": "hiring_manager", "source_url": ""},
        {
            "name": "Sam Roe",
            "title": "Technical Recruiter",
            "role": "recruiter",
            "profile_url": "javascript:alert(1)",
            "source_url": "https://blog.example/sam",
            "confidence": "weird",
        },
        {"name": "dana lee", "title": "Dup", "role": "recruiter", "source_url": "https://acme.example/dup"},
        {"name": "Pat Kim", "role": "team_member", "source_url": "https://acme.example/pat"},
        {"name": "Extra Person", "role": "team_member", "source_url": "https://acme.example/extra"},
    ],
    "email_pattern": "first.last@acme.example",
}


class ContactsProvider(LLMProvider):
    def __init__(self):
        self.config = ProviderConfig(type="openai", model="m", web_search=True)
        self.agent_calls = 0
        self.message_models: list[str] = []
        self.users: list[str] = []

    async def test_connection(self):
        raise NotImplementedError

    async def complete_json(self, system, user, json_schema, web_search=False):
        self.message_models.append(self.config.model)
        self.users.append(user)
        return {"subject": "Following up", "body": "Hello Dana, I applied last week."}

    async def run_agent(self, system, user, tools, max_steps=8):
        self.agent_calls += 1
        assert "linkedin.com" in system
        return AgentResult(
            text=json.dumps(AGENT_CONTACTS),
            tool_calls=[],
            citations=["https://acme.example/team", "https://acme.example/pat"],
        )


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLERADAR_DATA_DIR", str(tmp_path))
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
    fake = ContactsProvider()
    monkeypatch.setattr(runner, "build_provider", lambda config: fake)
    monkeypatch.setattr(contacts_api, "build_provider", lambda config: _with_model(fake, config))
    return fake


def _with_model(fake: ContactsProvider, config: ProviderConfig) -> ContactsProvider:
    fake.config = config
    return fake


async def _setup(
    web_search: bool = True, with_provider: bool = True, description: str = "Build things.", **fields
):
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
            description=description,
            content_hash="job-v1",
        )
        s.add_all([resume, job])
        if with_provider:
            s.add(
                Provider(type="openai", name="OA", model="m", web_search=web_search, is_active=True, **fields)
            )
        await s.commit()
        return resume.id, job.id


def _url(job_id: int) -> str:
    return f"/api/jobs/{job_id}/contacts"


def _job(description: str) -> Job:
    return Job(
        company_name="Acme", title="Eng", canonical_url="https://acme.example/j", description=description
    )


def test_posting_emails_are_found_and_noise_addresses_skipped():
    found = generate.parse_posting(
        _job(
            "Email jane.doe@acme.example. Questions: privacy@acme.example, noreply@acme.example, "
            "accommodations@acme.example, DoNotReply@acme.example."
        )
    )

    assert [(c["email"], c["source"], c["source_url"]) for c in found] == [
        ("jane.doe@acme.example", "posting", "https://acme.example/j")
    ]


def test_generic_recruiting_inboxes_are_kept_as_recruiter_contacts():
    [contact] = generate.parse_posting(_job("Apply via careers@acme.example today"))

    assert contact["email"] == "careers@acme.example"
    assert contact["role"] == "recruiter"


def test_posting_reach_out_phrases_yield_named_contacts():
    found = generate.parse_posting(
        _job(
            "Please reach out to Dana Lee with questions. You can also Contact Us or contact Human Resources."
        )
    )

    assert [c["name"] for c in found] == ["Dana Lee"]
    assert found[0]["source"] == "posting"


def test_posting_emails_are_deduped_and_html_is_stripped():
    found = generate.parse_posting(_job("<p>Mail <b>a@acme.example</b> or A@acme.example</p>"))

    assert [c["email"] for c in found] == ["a@acme.example"]


def test_filter_drops_unsourced_marks_uncited_dedupes_and_caps():
    kept = generate.filter_contacts(
        AGENT_CONTACTS["contacts"], ["https://acme.example/team", "https://www.acme.example/pat"]
    )

    assert [c["name"] for c in kept] == ["Dana Lee", "Sam Roe", "Pat Kim"]
    dana, sam, pat = kept
    assert dana["unverified"] is False and pat["unverified"] is False and sam["unverified"] is True
    assert dana["profile_url"] == "https://www.linkedin.com/in/dana-lee"
    assert sam["profile_url"] is None and sam["confidence"] == "low"
    assert all(c["source"] == "ai" for c in kept)


async def test_find_runs_in_background_and_merges_posting_and_agent(client, provider):
    _, job_id = await _setup(description="Reach out to Ann Wu about this role.")
    assert (await client.get(_url(job_id))).json() is None

    started = await client.post(_url(job_id))
    assert started.status_code == 202 and started.json()["status"] == "pending"
    await runner.wait_idle()
    out = (await client.get(_url(job_id))).json()

    assert out["status"] == "ready", out
    assert [c["name"] for c in out["contacts"]] == ["Ann Wu", "Dana Lee", "Sam Roe", "Pat Kim"]
    assert out["email_pattern"] == "first.last@acme.example"
    assert out["model"] == "m"


async def test_without_search_only_the_posting_is_used_with_a_note(client, provider):
    _, job_id = await _setup(web_search=False, description="Write to jobs@acme.example")
    await client.post(_url(job_id))
    await runner.wait_idle()
    out = (await client.get(_url(job_id))).json()

    assert out["status"] == "ready"
    assert [c["email"] for c in out["contacts"]] == ["jobs@acme.example"]
    assert any("search" in n.lower() for n in out["notes"])
    assert provider.agent_calls == 0


async def test_agent_failure_with_nothing_else_marks_failed(client, provider, monkeypatch):
    async def boom(*args, **kwargs):
        raise RuntimeError("search exploded")

    monkeypatch.setattr(provider, "run_agent", boom)
    _, job_id = await _setup()
    await client.post(_url(job_id))
    await runner.wait_idle()
    out = (await client.get(_url(job_id))).json()

    assert out["status"] == "failed" and "search exploded" in out["error"]


async def test_pending_is_not_started_twice_and_ready_needs_force(client, provider):
    _, job_id = await _setup()
    first, second = await client.post(_url(job_id)), await client.post(_url(job_id))
    assert first.json()["id"] == second.json()["id"]
    await runner.wait_idle()
    assert provider.agent_calls == 1

    await client.post(_url(job_id))
    await runner.wait_idle()
    assert provider.agent_calls == 1
    assert (await client.post(_url(job_id), params={"force": True})).json()["status"] == "pending"
    await runner.wait_idle()
    assert provider.agent_calls == 2


async def test_startup_marks_interrupted_lookups_failed(client, provider):
    _, job_id = await _setup()
    async with db.sessionmaker()() as s:
        s.add(JobContacts(job_id=job_id, status="pending"))
        await s.commit()
    await runner.recover_interrupted()
    out = (await client.get(_url(job_id))).json()

    assert out["status"] == "failed" and "restart" in out["error"]


async def test_unknown_job_is_404(client):
    assert (await client.get(_url(999))).status_code == 404
    assert (await client.post(_url(999))).status_code == 404


async def test_message_uses_the_writing_model(client, provider):
    resume_id, job_id = await _setup(writing_model="prose")

    res = await client.post(
        f"/api/resumes/{resume_id}/jobs/{job_id}/contacts/message", json={"name": "Dana Lee", "title": "EM"}
    )

    assert res.status_code == 200, res.text
    assert res.json() == {"subject": "Following up", "body": "Hello Dana, I applied last week."}
    assert provider.message_models == ["prose"]
    assert "Dana Lee" in provider.users[0] and "C++ systems engineer" in provider.users[0]
    async with db.sessionmaker()() as s:
        assert (await s.scalars(select(JobContacts))).all() == []


async def test_message_errors(client, provider):
    resume_id, job_id = await _setup(with_provider=False)
    body = {"name": "Dana Lee", "title": "EM"}

    def message(resume: int, job: int):
        return client.post(f"/api/resumes/{resume}/jobs/{job}/contacts/message", json=body)

    assert (await message(resume_id, job_id)).status_code == 409
    assert (await message(resume_id, 999)).status_code == 404
    assert (await message(999, job_id)).status_code == 404
