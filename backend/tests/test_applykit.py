import asyncio
import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import select, update

from roleradar import db
from roleradar.ai.providers import LLMProvider, ProviderConfig
from roleradar.applykit import fill, forms, runner
from roleradar.config import get_settings
from roleradar.models import OWNER_ID, ApplyKit, Company, CoverLetter, Job, Provider, Resume, UserCompany
from roleradar.schemas import ApplicantProfile, ApplyQuestion

FIXTURE = Path(__file__).parent / "fixtures" / "ats" / "greenhouse_job_questions.json"
ASHBY_FIXTURE = Path(__file__).parent / "fixtures" / "ats" / "ashby_job_posting.json"
ASHBY_GRAPHQL_URL = "https://jobs.ashbyhq.com/api/non-user-graphql"
ASHBY_JOB_URL = "https://jobs.ashbyhq.com/acme/uuid-1"
GH_JOB_URL = "https://boards-api.greenhouse.io/v1/boards/acme/jobs/4001"
EMAIL, PHONE = "alex.trader@example.com", "+1 (555) 010-1234"
RESUME_TEXT = f"Alex Trader. {EMAIL} {PHONE}. Built a lock-free gateway in C++."
PROFILE = {
    "first_name": "Alex",
    "last_name": "Trader",
    "email": EMAIL,
    "phone": PHONE,
    "location": "New York, NY",
    "linkedin": "https://linkedin.com/in/alextrader",
    "work_authorization_us": "US citizen",
    "requires_sponsorship_us": False,
    "eeo_gender": "Male",
    "eeo_race_ethnicity": "Asian",
    "eeo_veteran_status": "I am not a protected veteran",
    "eeo_disability_status": "",
    "standard_answers": [{"question": "Preferred pronouns?", "answer": "he/him"}],
}


class KitProvider(LLMProvider):
    def __init__(self):
        self.config = ProviderConfig(type="openai", model="m")
        self.calls: list[dict] = []
        self.fail: Exception | None = None
        self.gate: asyncio.Event | None = None
        self.reply: dict = default_reply()

    async def test_connection(self):
        raise NotImplementedError

    async def run_agent(self, system, user, tools, max_steps=8):
        raise NotImplementedError

    async def complete_json(self, system, user, json_schema, web_search=False):
        self.calls.append({"system": system, "user": user, "schema": json_schema, "web_search": web_search})
        if self.gate:
            await self.gate.wait()
        if self.fail:
            raise self.fail
        return self.reply


def default_reply() -> dict:
    return {
        "answers": [
            {"key": "question_1002", "value": "I love gateways.", "confidence": "high", "note": ""},
            {"key": "question_1003", "value": "1", "confidence": "high", "note": ""},
            {
                "key": "question_1004",
                "value": "",
                "values": ["11", "12"],
                "confidence": "low",
                "note": "guess",
            },
        ]
    }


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
    fake = KitProvider()
    monkeypatch.setattr(runner, "build_provider", lambda config: fake)
    return fake


@pytest.fixture
def board():
    with respx.mock(assert_all_called=False) as router:
        route = router.get(GH_JOB_URL).respond(json=json.loads(FIXTURE.read_text()))
        yield route


async def _setup(tmp_path, with_provider: bool = True) -> tuple[int, int]:
    resume_file = tmp_path / "resume.md"
    resume_file.write_text(RESUME_TEXT)
    async with db.sessionmaker()() as s:
        company = Company(name="Acme", category="Trading", ats_type="greenhouse", slug="acme")
        s.add(company)
        await s.flush()
        s.add(UserCompany(user_id=OWNER_ID, company_id=company.id, category="Trading"))
        resume = Resume(
            label="Systems",
            filename="resume.md",
            file_type="md",
            file_path=str(resume_file),
            extracted_text=RESUME_TEXT,
            content_hash="r",
        )
        job = Job(
            company_id=company.id,
            company_name="Acme",
            source="greenhouse",
            external_id="4001",
            canonical_url="https://boards.greenhouse.io/acme/jobs/4001",
            title="Senior C++ Engineer",
            normalized_title="senior c++ engineer",
            description="Lock-free, atomics, kernel bypass.",
            content_hash="job-v1",
        )
        s.add_all([resume, job])
        if with_provider:
            s.add(Provider(type="openai", name="OA", model="m", is_active=True))
        await s.commit()
        return resume.id, job.id


def _path(resume_id: int, job_id: int) -> str:
    return f"/api/resumes/{resume_id}/jobs/{job_id}/apply-kit"


async def _prepare(client, resume_id, job_id, **body) -> dict:
    started = await client.post(_path(resume_id, job_id), json=body)
    assert started.status_code == 202, started.text
    await runner.wait_idle()
    return (await client.get(_path(resume_id, job_id))).json()


async def _save_profile(client, **overrides) -> None:
    resp = await client.put("/api/applicant-profile", json={**PROFILE, **overrides})
    assert resp.status_code == 200, resp.text


def _job(source="greenhouse", url="https://example.com/x", external_id=None) -> Job:
    return Job(source=source, canonical_url=url, external_id=external_id, company_name="Acme", title="t")


def _option(value: str, label: str) -> dict:
    return {"value": value, "label": label}


def _question(key="q", label="Q", kind="text", group="custom", required=False, options=()) -> ApplyQuestion:
    return ApplyQuestion(
        key=key, label=label, kind=kind, group=group, required=required, options=list(options)
    )


# --- applicant profile ---------------------------------------------------------------------------


async def test_profile_defaults_then_round_trips(client):
    empty = (await client.get("/api/applicant-profile")).json()
    assert empty["email"] == "" and empty["requires_sponsorship_us"] is None
    assert empty["standard_answers"] == []

    await _save_profile(client)
    saved = (await client.get("/api/applicant-profile")).json()
    assert saved["email"] == EMAIL and saved["requires_sponsorship_us"] is False
    assert saved["standard_answers"] == [{"question": "Preferred pronouns?", "answer": "he/him"}]


# --- resolve_board -------------------------------------------------------------------------------


def test_resolve_board_prefers_the_company_slug_when_ats_matches():
    company = Company(name="Acme", category="x", ats_type="lever", slug="acme-co")
    job = _job("lever", "https://careers.acme.com/role", external_id="abc")
    assert forms.resolve_board(job, company) == ("lever", "acme-co", "abc")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://boards.greenhouse.io/acme/jobs/4001", ("greenhouse", "acme", "4001")),
        ("https://job-boards.greenhouse.io/acme/jobs/4001?gh_src=x", ("greenhouse", "acme", "4001")),
        ("https://jobs.lever.co/acme/0f1e-22", ("lever", "acme", "0f1e-22")),
        ("https://jobs.lever.co/acme/0f1e-22/apply", ("lever", "acme", "0f1e-22")),
        ("https://jobs.ashbyhq.com/acme/uuid-1", ("ashby", "acme", "uuid-1")),
        ("https://acme.example/careers/1", None),
    ],
)
def test_resolve_board_parses_each_url_format(url, expected):
    assert forms.resolve_board(_job("ai_discovery", url), None) == expected


def test_resolve_board_ignores_a_company_on_another_ats():
    company = Company(name="Acme", category="x", ats_type="ashby", slug="acme")
    job = _job("ai_discovery", "https://boards.greenhouse.io/acme/jobs/9", external_id="9")
    assert forms.resolve_board(job, company) == ("greenhouse", "acme", "9")


# --- fetch_questions -----------------------------------------------------------------------------


@respx.mock
async def test_greenhouse_questions_are_normalised():
    route = respx.get(GH_JOB_URL).respond(json=json.loads(FIXTURE.read_text()))
    company = Company(name="Acme", category="x", ats_type="greenhouse", slug="acme")
    async with httpx.AsyncClient() as http:
        questions, apply_url, note = await forms.fetch_questions(
            http, _job(external_id="4001", url="https://boards.greenhouse.io/acme/jobs/4001"), company
        )
    assert route.calls.last.request.url.params["questions"] == "true"
    by_key = {q.key: q for q in questions}
    assert apply_url == "https://boards.greenhouse.io/acme/jobs/4001" and note is None

    assert by_key["first_name"].group == "standard" and by_key["first_name"].required
    assert by_key["resume"].kind == "file" and "resume_text" not in by_key
    assert "tracking" not in by_key
    assert by_key["question_1002"].kind == "textarea" and by_key["question_1002"].group == "custom"
    auth = by_key["question_1003"]
    assert auth.kind == "select"
    assert [o.model_dump() for o in auth.options] == [_option("1", "Yes"), _option("0", "No")]
    assert by_key["question_1004"].kind == "multiselect"
    assert by_key["job_application_location"].group == "location"
    gender = by_key["demographic_501"]
    assert gender.group == "demographic" and gender.kind == "select"
    assert gender.options[0].model_dump() == _option("9001", "Male")
    assert by_key["demographic_502"].kind == "multiselect"
    assert by_key["veteran_status"].group == "compliance" and len(by_key["veteran_status"].options) == 3
    assert by_key["disability_status"].group == "compliance"
    assert len(questions) == len({q.key for q in questions})


@respx.mock
async def test_greenhouse_without_optional_sections_still_parses():
    respx.get(GH_JOB_URL).respond(
        json={
            "questions": [
                {"label": "Email", "required": True, "fields": [{"name": "email", "type": "input_text"}]}
            ]
        }
    )
    company = Company(name="Acme", category="x", ats_type="greenhouse", slug="acme")
    async with httpx.AsyncClient() as http:
        questions, _, _ = await forms.fetch_questions(http, _job(external_id="4001"), company)
    assert [q.key for q in questions] == ["email"]


@respx.mock
@pytest.mark.parametrize("failure", [404, 500])
async def test_greenhouse_failure_falls_back_to_the_standard_fields(failure):
    respx.get(GH_JOB_URL).respond(failure)
    company = Company(name="Acme", category="x", ats_type="greenhouse", slug="acme")
    async with httpx.AsyncClient() as http:
        questions, apply_url, note = await forms.fetch_questions(
            http, _job(external_id="4001", url="https://boards.greenhouse.io/acme/jobs/4001"), company
        )
    keys = [q.key for q in questions]
    assert {"first_name", "last_name", "email", "phone", "resume", "cover_letter"} <= set(keys)
    assert apply_url == "https://boards.greenhouse.io/acme/jobs/4001"
    assert note and "extra questions" in note


@pytest.mark.parametrize(
    ("source", "url", "apply_url"),
    [
        ("lever", "https://jobs.lever.co/acme/abc", "https://jobs.lever.co/acme/abc/apply"),
        ("ashby", "https://jobs.ashbyhq.com/acme/uuid", "https://jobs.ashbyhq.com/acme/uuid/application"),
        (
            "ashby",
            "https://jobs.ashbyhq.com/acme/uuid?utm_source=x",
            "https://jobs.ashbyhq.com/acme/uuid/application",
        ),
        ("custom", "https://acme.example/jobs/1", "https://acme.example/jobs/1"),
    ],
)
async def test_other_boards_get_the_standard_fields_and_a_note(source, url, apply_url):
    async with httpx.AsyncClient() as http:
        questions, link, note = await forms.fetch_questions(
            http, _job(source, url), None, ashby_form_api=False
        )
    assert link == apply_url
    assert note == "This site may ask extra questions not shown here."
    keys = {q.key for q in questions}
    assert {"first_name", "last_name", "email", "phone", "current_company", "linkedin", "github"} <= keys
    assert {"website", "resume", "cover_letter"} <= keys
    assert {q.group for q in questions} == {"standard"}


# --- Ashby questions -----------------------------------------------------------------------------


def _ashby_job() -> Job:
    return _job("ashby", ASHBY_JOB_URL, external_id="uuid-1")


@respx.mock
async def test_ashby_questions_are_read_from_the_job_page_graphql():
    route = respx.post(ASHBY_GRAPHQL_URL).respond(json=json.loads(ASHBY_FIXTURE.read_text()))
    async with httpx.AsyncClient() as http:
        questions, apply_url, note = await forms.fetch_questions(http, _ashby_job(), None)

    sent = json.loads(route.calls.last.request.content)
    assert route.calls.last.request.url.params["op"] == "ApiJobPosting"
    assert sent["operationName"] == "ApiJobPosting"
    assert sent["variables"] == {"organizationHostedJobsPageName": "acme", "jobPostingId": "uuid-1"}
    assert apply_url == f"{ASHBY_JOB_URL}/application"

    by_key = {q.key: q for q in questions}
    assert by_key["_systemfield_name"].group == "standard" and by_key["_systemfield_name"].required
    assert by_key["_systemfield_resume"].kind == "file"
    assert by_key["_systemfield_location"].kind == "text"
    assert by_key["path-why"].kind == "textarea" and by_key["path-why"].group == "custom"
    auth = by_key["path-auth"]
    assert auth.kind == "select"
    assert [(o.value, o.label) for o in auth.options] == [("true", "Yes"), ("false", "No")]
    assert [(o.value, o.label) for o in by_key["path-source"].options] == [
        ("ref", "Referral"),
        ("board", "Job board"),
    ]
    assert by_key["path-start"].kind == "text"
    assert by_key["path-arbitration"].kind == "multiselect"
    assert by_key["path-odd"].kind == "text"
    assert note and "unrecognised" in note
    veteran = by_key["path-veteran"]
    assert veteran.group == "demographic" and veteran.kind == "select" and len(veteran.options) == 3


@respx.mock
@pytest.mark.parametrize(
    "reply",
    [
        {"status_code": 500},
        {"json": {"errors": [{"message": "boom"}], "data": {"jobPosting": None}}},
        {"json": {"data": {"jobPosting": None}}},
        {"json": {"data": {"jobPosting": {"applicationForm": {"sections": "nope"}}}}},
        {"json": ["not", "an", "object"]},
        {"content": b"<html>not json</html>"},
        {"json": {"data": {"jobPosting": {"applicationForm": {"sections": []}, "surveyForms": []}}}},
    ],
)
async def test_ashby_failures_fall_back_to_the_standard_fields(reply):
    respx.post(ASHBY_GRAPHQL_URL).respond(**reply)
    async with httpx.AsyncClient() as http:
        questions, apply_url, note = await forms.fetch_questions(http, _ashby_job(), None)
    assert {q.key for q in questions} >= {"first_name", "email", "resume"}
    assert apply_url == f"{ASHBY_JOB_URL}/application"
    assert note and "couldn't read" in note.lower() and "extra questions" in note


@respx.mock
async def test_ashby_timeout_falls_back_to_the_standard_fields():
    respx.post(ASHBY_GRAPHQL_URL).mock(side_effect=httpx.ConnectTimeout("slow"))
    async with httpx.AsyncClient() as http:
        questions, _, note = await forms.fetch_questions(http, _ashby_job(), None)
    assert "email" in {q.key for q in questions} and "couldn't read" in note.lower()


@respx.mock
async def test_ashby_form_api_can_be_switched_off():
    route = respx.post(ASHBY_GRAPHQL_URL).respond(json=json.loads(ASHBY_FIXTURE.read_text()))
    async with httpx.AsyncClient() as http:
        questions, _, note = await forms.fetch_questions(http, _ashby_job(), None, ashby_form_api=False)
    assert not route.called
    assert note == "This site may ask extra questions not shown here."
    assert "email" in {q.key for q in questions}


async def test_the_ashby_setting_defaults_on_and_round_trips(client):
    assert (await client.get("/api/admin/settings")).json()["ashby_form_api"] is True
    saved = await client.put("/api/admin/settings", json={"ashby_form_api": False})
    assert saved.json()["ashby_form_api"] is False
    assert (await client.get("/api/admin/settings")).json()["ashby_form_api"] is False


# --- legal acknowledgements ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "label",
    [
        "I acknowledge that I have read the Privacy Policy",
        "I certify that the information above is true",
        "I confirm that I am over 18",
        "I agree to the terms",
        "Consent to the processing of my personal data",
        "Arbitration Agreement",
        "I attest this is accurate",
        "Do you authorize us to run a background check?",
        "Background check authorization",
    ],
)
@pytest.mark.parametrize("kind", ["select", "multiselect", "text", "textarea"])
def test_legal_questions_are_never_pre_answered_nor_sent_to_the_ai(label, kind):
    question = _question("legal", label, kind, options=[_option("1", "Yes"), _option("0", "No")])
    answers, remaining = fill.fill_deterministic([question], _profile())
    assert remaining == []
    assert answers["legal"].value in ("", [])
    assert answers["legal"].needs_you is True and answers["legal"].confidence == "low"
    assert answers["legal"].note == "Read and tick this yourself"


@pytest.mark.parametrize(
    "label",
    [
        "Are you legally authorized to work in the United States?",
        "Can you confirm your preferred start date?",
        "Which certifications do you hold?",
        "Why do you want to work here?",
    ],
)
def test_ordinary_questions_are_not_mistaken_for_legal_ones(label):
    _, remaining = fill.fill_deterministic([_question("q", label, "textarea")], _profile())
    assert [q.key for q in remaining] == ["q"]


def test_legal_wording_beats_every_other_rule_even_in_eeo_groups():
    question = _question("g", "Gender: I consent to share this", "select", "demographic", options=GENDER)
    answers, remaining = fill.fill_deterministic([question], _profile())
    assert remaining == [] and answers["g"].needs_you is True and answers["g"].value == ""


def test_ordinary_blank_answers_are_not_marked_needs_you():
    answers, _ = fill.fill_deterministic([_question("p", "Phone", group="standard")], _profile(phone=""))
    assert answers["p"].needs_you is False


# --- deterministic fill --------------------------------------------------------------------------


def _profile(**overrides) -> ApplicantProfile:
    return ApplicantProfile.model_validate({**PROFILE, **overrides})


def test_contact_details_and_links_are_filled_from_the_profile():
    questions = [
        _question("first_name", "First Name", group="standard", required=True),
        _question("email", "Email", group="standard", required=True),
        _question("phone", "Phone", group="standard"),
        _question("question_1", "LinkedIn Profile"),
        _question("loc", "Location (City)", group="location"),
        _question("github", "GitHub"),
    ]
    answers, remaining = fill.fill_deterministic(questions, _profile(github=""))
    assert remaining == []
    assert answers["first_name"].value == "Alex"
    assert answers["email"].value == EMAIL and answers["phone"].value == PHONE
    assert answers["question_1"].value == PROFILE["linkedin"]
    assert answers["loc"].value == "New York, NY"
    assert answers["github"].value == "" and answers["github"].confidence == "low"
    assert answers["email"].confidence == "high"


def test_unmatched_questions_are_left_for_the_ai_and_files_are_skipped():
    questions = [
        _question("essay", "Why us?", kind="textarea"),
        _question("resume", "Resume/CV", kind="file", required=True),
    ]
    answers, remaining = fill.fill_deterministic(questions, _profile())
    assert [q.key for q in remaining] == ["essay"]
    assert answers["resume"].value == ""
    assert answers["resume"].confidence == "high"


def test_a_contact_question_with_an_empty_profile_is_blank_not_ai():
    questions = [_question("q9", "Your mobile phone number")]
    answers, remaining = fill.fill_deterministic(questions, _profile(phone=""))
    assert remaining == []
    assert answers["q9"].value == "" and answers["q9"].confidence == "low"
    assert "profile" in answers["q9"].note.lower()


GENDER = [_option("1", "Male"), _option("2", "Female"), _option("3", "Decline To Self Identify")]


def test_eeo_answers_match_option_labels_case_insensitively():
    questions = [_question("g", "Gender", "select", "demographic", options=GENDER)]
    answers, remaining = fill.fill_deterministic(questions, _profile(eeo_gender="male"))
    assert remaining == [] and answers["g"].value == "1" and answers["g"].confidence == "high"


def test_eeo_answers_match_by_containment_and_token_overlap():
    veteran = [
        _option("1", "I am not a protected veteran"),
        _option("2", "I identify as a protected veteran"),
        _option("3", "I don't wish to answer"),
    ]
    questions = [_question("v", "Veteran Status", "select", "compliance", options=veteran)]
    answers, _ = fill.fill_deterministic(questions, _profile(eeo_veteran_status="not a protected veteran"))
    assert answers["v"].value == "1"
    answers, _ = fill.fill_deterministic(questions, _profile(eeo_veteran_status="Veteran: not protected"))
    assert answers["v"].value == "1"


def test_declining_matches_the_decline_option_whatever_its_wording():
    veteran = [_option("1", "I am not a protected veteran"), _option("3", "I don't wish to answer")]
    questions = [_question("v", "Veteran Status", "select", "compliance", options=veteran)]
    answers, _ = fill.fill_deterministic(questions, _profile(eeo_veteran_status="Decline to self-identify"))
    assert answers["v"].value == "3"


def test_multiselect_eeo_returns_a_list_of_values():
    race = [_option("1", "White"), _option("2", "Asian")]
    questions = [_question("r", "Race", "multiselect", "demographic", options=race)]
    answers, _ = fill.fill_deterministic(questions, _profile(eeo_race_ethnicity="Asian"))
    assert answers["r"].value == ["2"]


def test_a_non_matching_or_empty_eeo_answer_is_blank_and_flagged_never_sent_to_the_ai():
    options = [_option("1", "Yes, I have a disability"), _option("2", "No, I do not")]
    questions = [
        _question("d", "Disability Status", "select", "compliance", options=options),
        _question("g", "Gender", "select", "demographic", options=GENDER),
    ]
    answers, remaining = fill.fill_deterministic(
        questions, _profile(eeo_disability_status="", eeo_gender="Nonbinary")
    )
    assert remaining == []
    for key in ("d", "g"):
        assert answers[key].value == "" and answers[key].confidence == "low" and answers[key].note


def test_an_unrecognised_demographic_question_is_never_sent_to_the_ai():
    questions = [_question("x", "Preferred hat size", "select", "demographic", options=GENDER)]
    answers, remaining = fill.fill_deterministic(questions, _profile())
    assert remaining == [] and answers["x"].value == ""


# --- AI answer validation ------------------------------------------------------------------------


def test_select_values_must_be_one_of_the_options():
    questions = [
        _question("a", "Authorized?", "select", options=[_option("1", "Yes"), _option("0", "No")]),
        _question("b", "Authorized too?", "select", options=[_option("1", "Yes"), _option("0", "No")]),
        _question("c", "Languages", "multiselect", options=[_option("11", "C++"), _option("12", "Rust")]),
        _question("d", "Languages too", "multiselect", options=[_option("11", "C++"), _option("12", "Rust")]),
    ]
    reply = {
        "answers": [
            {"key": "a", "value": "1", "confidence": "high", "note": ""},
            {"key": "b", "value": "Maybe", "confidence": "high", "note": ""},
            {"key": "c", "value": "", "values": ["11", "12"], "confidence": "high", "note": ""},
            {"key": "d", "value": "", "values": ["11", "99"], "confidence": "high", "note": ""},
            {"key": "ghost", "value": "x", "confidence": "high", "note": ""},
        ]
    }
    answers = fill.validate_ai_answers(questions, reply)
    assert answers["a"].value == "1" and answers["a"].confidence == "high"
    assert answers["b"].value == "" and answers["b"].confidence == "low"
    assert answers["c"].value == ["11", "12"]
    assert answers["d"].value == [] and answers["d"].confidence == "low"
    assert "ghost" not in answers


def test_missing_ai_answers_are_blank_and_required_blanks_are_flagged():
    questions = [_question("a", "Essay", "textarea", required=True), _question("b", "Other", "text")]
    answers = fill.validate_ai_answers(
        questions, {"answers": [{"key": "a", "value": "  ", "confidence": "high", "note": ""}]}
    )
    assert answers["a"].confidence == "low" and "required" in answers["a"].note.lower()
    assert answers["b"].value == "" and answers["b"].confidence == "low"


def test_a_garbled_reply_blanks_everything_instead_of_raising():
    questions = [_question("a", "Essay", "textarea")]
    assert fill.validate_ai_answers(questions, {"answers": "nope"})["a"].value == ""


# --- generation through the API ------------------------------------------------------------------


async def test_prepare_goes_pending_then_ready_with_every_group_answered(client, provider, board, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    await _save_profile(client)
    assert (await client.get(_path(resume_id, job_id))).json() is None
    provider.gate = asyncio.Event()

    started = await client.post(_path(resume_id, job_id), json={})
    assert started.status_code == 202 and started.json()["status"] == "pending"
    provider.gate.set()
    await runner.wait_idle()

    kit = (await client.get(_path(resume_id, job_id))).json()
    assert kit["status"] == "ready", kit
    assert kit["ats"] == "greenhouse" and kit["stale"] is False
    assert kit["apply_url"] == "https://boards.greenhouse.io/acme/jobs/4001"
    answers = kit["answers"]
    assert answers["first_name"]["value"] == "Alex" and answers["email"]["value"] == EMAIL
    assert answers["question_1001"]["value"] == PROFILE["linkedin"]
    assert answers["job_application_location"]["value"] == "New York, NY"
    assert answers["demographic_501"]["value"] == "9001"
    assert answers["demographic_502"]["value"] == ["9102"]
    assert answers["veteran_status"]["value"] == "1"
    assert answers["disability_status"]["value"] == "" and answers["disability_status"]["confidence"] == "low"
    assert answers["question_1002"]["value"] == "I love gateways."
    assert answers["question_1003"]["value"] == "1"
    assert (
        answers["question_1004"]["value"] == ["11", "12"] and answers["question_1004"]["confidence"] == "low"
    )
    assert len(provider.calls) == 1 and provider.calls[0]["web_search"] is False
    assert "application assistant" in provider.calls[0]["system"]


async def test_the_ai_prompt_never_contains_contact_details_or_eeo_answers(client, provider, board, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    await _save_profile(client)
    await _prepare(client, resume_id, job_id)

    call = provider.calls[0]
    prompt = call["system"] + call["user"] + json.dumps(call["schema"])
    for secret in (EMAIL, PHONE, "555", "010-1234", "Male", "protected veteran", "Asian", "Decline"):
        assert secret not in prompt, secret
    assert "lock-free gateway" in call["user"]
    assert "US citizen" in call["user"] and "he/him" in call["user"]
    assert "question_1002" in call["user"] and "question_1003" in call["user"]
    for deterministic in ("first_name", "email", "demographic_501", "veteran_status", "question_1001"):
        assert deterministic not in call["user"]


async def test_contact_details_in_the_resume_are_scrubbed_even_without_a_profile(
    client, provider, board, tmp_path
):
    resume_id, job_id = await _setup(tmp_path)
    await _prepare(client, resume_id, job_id)
    user = provider.calls[0]["user"]
    assert EMAIL not in user and "555" not in user and "lock-free gateway" in user


async def test_invalid_select_values_from_the_model_are_blanked(client, provider, board, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    provider.reply = {
        "answers": [
            {"key": "question_1002", "value": "ok", "confidence": "high", "note": ""},
            {"key": "question_1003", "value": "Definitely", "confidence": "high", "note": ""},
            {"key": "question_1004", "value": "", "values": ["11", "nope"], "confidence": "high", "note": ""},
        ]
    }
    answers = (await _prepare(client, resume_id, job_id))["answers"]
    for key in ("question_1003", "question_1004"):
        assert answers[key]["value"] in ("", []) and answers[key]["confidence"] == "low"


async def test_without_a_provider_the_deterministic_part_is_still_produced(client, provider, board, tmp_path):
    resume_id, job_id = await _setup(tmp_path, with_provider=False)
    await _save_profile(client)
    kit = await _prepare(client, resume_id, job_id)
    assert kit["status"] == "ready" and kit["provider"] is None
    assert kit["answers"]["email"]["value"] == EMAIL
    assert kit["answers"]["veteran_status"]["value"] == "1"
    essay = kit["answers"]["question_1002"]
    assert essay["value"] == "" and essay["confidence"] == "low" and "provider" in essay["note"].lower()
    assert provider.calls == []


async def test_standard_fields_only_for_a_lever_job(client, provider, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    async with db.sessionmaker()() as s:
        await s.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(source="lever", external_id="abc", canonical_url="https://jobs.lever.co/acme/abc")
        )
        await s.commit()
    await _save_profile(client)
    kit = await _prepare(client, resume_id, job_id)
    assert kit["ats"] == "lever" and kit["apply_url"].endswith("/abc/apply")
    assert "extra questions" in kit["coverage_note"]
    assert kit["answers"]["linkedin"]["value"] == PROFILE["linkedin"]
    assert provider.calls == []


async def test_unreachable_greenhouse_falls_back_to_the_standard_fields(client, provider, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    with respx.mock() as router:
        router.get(GH_JOB_URL).respond(404)
        kit = await _prepare(client, resume_id, job_id)
    assert kit["status"] == "ready" and "extra questions" in kit["coverage_note"]
    assert {q["key"] for q in kit["questions"]} >= {"first_name", "email", "resume"}


async def test_file_questions_link_the_resume_and_the_cover_letter_when_one_exists(
    client, provider, board, tmp_path
):
    resume_id, job_id = await _setup(tmp_path)
    kit = await _prepare(client, resume_id, job_id)
    assert kit["files"]["resume"] == f"/api/resumes/{resume_id}/file"
    assert kit["files"]["cover_letter"] is None

    async with db.sessionmaker()() as s:
        s.add(CoverLetter(job_id=job_id, resume_id=resume_id, status="ready", body="Dear Acme"))
        await s.commit()
    kit = (await client.get(_path(resume_id, job_id))).json()
    assert (
        kit["files"]["cover_letter"]
        == f"/api/resumes/{resume_id}/jobs/{job_id}/cover-letter/download?format=docx"
    )


async def test_resume_file_endpoint_serves_the_original_document(client, tmp_path):
    resume_id, _ = await _setup(tmp_path)
    resp = await client.get(f"/api/resumes/{resume_id}/file")
    assert resp.status_code == 200 and resp.text == RESUME_TEXT
    assert "resume.md" in resp.headers["content-disposition"]
    assert (await client.get("/api/resumes/999/file")).status_code == 404


# --- edits, regenerate, staleness ----------------------------------------------------------------


async def test_saved_edits_are_marked_edited_and_survive_a_regenerate(client, provider, board, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    await _prepare(client, resume_id, job_id)
    saved = await client.put(_path(resume_id, job_id), json={"answers": {"question_1002": "My own words."}})
    assert saved.status_code == 200
    essay = saved.json()["answers"]["question_1002"]
    assert essay["value"] == "My own words." and essay["edited"] is True and essay["confidence"] == "high"
    assert saved.json()["answers"]["question_1003"]["edited"] is False

    provider.reply = {
        "answers": [{"key": "question_1002", "value": "AI again", "confidence": "high", "note": ""}]
    }
    kit = await _prepare(client, resume_id, job_id)
    assert kit["answers"]["question_1002"] == {**essay}
    assert "question_1002" not in provider.calls[1]["user"]


async def test_force_discards_edits(client, provider, board, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    await _prepare(client, resume_id, job_id)
    await client.put(_path(resume_id, job_id), json={"answers": {"question_1002": "My own words."}})
    kit = await _prepare(client, resume_id, job_id, force=True)
    essay = kit["answers"]["question_1002"]
    assert essay["value"] == "I love gateways." and essay["edited"] is False


async def test_an_unchanged_value_is_not_marked_edited(client, provider, board, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    await _prepare(client, resume_id, job_id)
    same = await client.put(_path(resume_id, job_id), json={"answers": {"question_1002": "I love gateways."}})
    assert same.json()["answers"]["question_1002"]["edited"] is False


async def test_edit_errors(client, provider, board, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    assert (await client.put(_path(resume_id, job_id), json={"answers": {"a": "b"}})).status_code == 404
    await _prepare(client, resume_id, job_id)
    assert (await client.put(_path(resume_id, job_id), json={"answers": {"nope": "b"}})).status_code == 422
    provider.gate = asyncio.Event()
    await client.post(_path(resume_id, job_id), json={})
    assert (
        await client.put(_path(resume_id, job_id), json={"answers": {"question_1002": "x"}})
    ).status_code == 409
    provider.gate.set()


async def test_stale_after_a_job_resume_or_profile_change(client, provider, board, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    await _save_profile(client)
    assert (await _prepare(client, resume_id, job_id))["stale"] is False

    async def mutate(model, ident, **values):
        async with db.sessionmaker()() as s:
            await s.execute(update(model).where(model.id == ident).values(**values))
            await s.commit()

    await mutate(Job, job_id, content_hash="job-v2")
    assert (await client.get(_path(resume_id, job_id))).json()["stale"] is True
    assert (await _prepare(client, resume_id, job_id))["stale"] is False

    await _save_profile(client, notice_period="2 weeks")
    assert (await client.get(_path(resume_id, job_id))).json()["stale"] is True
    assert (await _prepare(client, resume_id, job_id))["stale"] is False

    await mutate(Resume, resume_id, extracted_text="Different resume")
    assert (await client.get(_path(resume_id, job_id))).json()["stale"] is True


# --- runner states -------------------------------------------------------------------------------


async def test_failure_is_recorded_and_retry_works(client, provider, board, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    provider.fail = RuntimeError("model fell over")
    kit = await _prepare(client, resume_id, job_id)
    assert kit["status"] == "failed" and "model fell over" in kit["error"]

    provider.fail = None
    assert (await _prepare(client, resume_id, job_id))["status"] == "ready"


async def test_pending_kit_is_not_started_twice(client, provider, board, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    provider.gate = asyncio.Event()
    await client.post(_path(resume_id, job_id), json={})
    await client.post(_path(resume_id, job_id), json={"force": True})
    provider.gate.set()
    await runner.wait_idle()
    assert len(provider.calls) == 1


async def test_post_without_a_body_is_accepted_and_unknown_ids_are_404(client, provider, board, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    assert (await client.post(_path(resume_id, job_id))).status_code == 202
    assert (await client.get(_path(resume_id + 9, job_id))).status_code == 404
    assert (await client.post(_path(resume_id, job_id + 9), json={})).status_code == 404


async def test_recover_interrupted_fails_pending_kits(client, provider, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    async with db.sessionmaker()() as s:
        s.add(ApplyKit(job_id=job_id, resume_id=resume_id, status="pending"))
        await s.commit()
    await runner.recover_interrupted()
    kit = (await client.get(_path(resume_id, job_id))).json()
    assert kit["status"] == "failed" and "restart" in kit["error"]


async def test_stuck_pending_kit_can_be_restarted_after_timeout(
    client, provider, board, tmp_path, monkeypatch
):
    resume_id, job_id = await _setup(tmp_path)
    async with db.sessionmaker()() as s:
        s.add(ApplyKit(job_id=job_id, resume_id=resume_id, status="pending"))
        await s.commit()
    monkeypatch.setattr(runner, "PENDING_TIMEOUT", timedelta(0))
    assert (await _prepare(client, resume_id, job_id))["status"] == "ready"


async def test_deleting_the_job_or_resume_removes_its_kits(client, provider, board, tmp_path):
    resume_id, job_id = await _setup(tmp_path)
    await _prepare(client, resume_id, job_id)
    async with db.sessionmaker()() as s:
        await s.delete(await s.get(Job, job_id))
        await s.commit()
        assert (await s.scalars(select(ApplyKit))).all() == []


# --- legal acknowledgements and Ashby through the API --------------------------------------------


async def test_greenhouse_legal_questions_stay_blank_flagged_and_out_of_the_ai_prompt(
    client, provider, board, tmp_path
):
    resume_id, job_id = await _setup(tmp_path)
    await _save_profile(client)
    kit = await _prepare(client, resume_id, job_id)
    for key in ("question_1005", "question_1006"):
        answer = kit["answers"][key]
        assert answer["value"] in ("", []) and answer["needs_you"] is True
        assert answer["note"] == "Read and tick this yourself"
        assert key not in provider.calls[0]["user"]
    assert (
        "Privacy Policy" not in provider.calls[0]["user"]
        and "background check" not in provider.calls[0]["user"]
    )

    saved = await client.put(_path(resume_id, job_id), json={"answers": {"question_1005": ["1"]}})
    ticked = saved.json()["answers"]["question_1005"]
    assert ticked["value"] == ["1"] and ticked["needs_you"] is False and ticked["edited"] is True


async def _ashby_setup(client, tmp_path, **settings) -> tuple[int, int]:
    resume_id, job_id = await _setup(tmp_path)
    async with db.sessionmaker()() as s:
        await s.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(source="ashby", external_id="uuid-1", canonical_url=ASHBY_JOB_URL, company_id=None)
        )
        await s.commit()
    await _save_profile(client)
    if settings:
        assert (await client.put("/api/admin/settings", json=settings)).status_code == 200
    return resume_id, job_id


async def test_ashby_kit_fills_survey_and_system_fields_and_leaves_the_acknowledgement_to_the_user(
    client, provider, tmp_path
):
    resume_id, job_id = await _ashby_setup(client, tmp_path)
    provider.reply = {
        "answers": [
            {"key": "path-why", "value": "Because Rust.", "confidence": "high", "note": ""},
            {"key": "path-auth", "value": "true", "confidence": "high", "note": ""},
            {"key": "path-source", "value": "carrier pigeon", "confidence": "high", "note": ""},
            {"key": "path-start", "value": "", "confidence": "low", "note": "No start date in profile"},
            {"key": "path-odd", "value": "x", "confidence": "low", "note": ""},
        ]
    }
    with respx.mock() as router:
        router.post(ASHBY_GRAPHQL_URL).respond(json=json.loads(ASHBY_FIXTURE.read_text()))
        kit = await _prepare(client, resume_id, job_id)

    assert kit["status"] == "ready" and kit["ats"] == "ashby"
    answers = kit["answers"]
    assert answers["_systemfield_name"]["value"] == "Alex Trader"
    assert answers["_systemfield_email"]["value"] == EMAIL
    assert answers["_systemfield_location"]["value"] == "New York, NY"
    assert answers["path-linkedin"]["value"] == PROFILE["linkedin"]
    assert answers["path-veteran"]["value"] == "v1"
    assert answers["path-why"]["value"] == "Because Rust."
    assert answers["path-auth"]["value"] == "true"
    assert answers["path-source"]["value"] == "" and answers["path-source"]["confidence"] == "low"
    assert answers["path-start"]["value"] == "" and answers["path-start"]["confidence"] == "low"
    assert answers["path-arbitration"]["needs_you"] is True and answers["path-arbitration"]["value"] == []
    assert kit["files"]["_systemfield_resume"] == f"/api/resumes/{resume_id}/file"

    call = provider.calls[0]
    prompt = call["system"] + call["user"]
    for secret in (EMAIL, "555", "protected veteran", "Arbitration", "arbitration", "Veteran"):
        assert secret not in prompt, secret
    for asked in ("path-why", "path-auth", "path-source", "path-start", "path-odd"):
        assert asked in call["user"]
    for deterministic in ("path-veteran", "path-arbitration", "path-linkedin", "_systemfield_email"):
        assert deterministic not in call["user"]


async def test_ashby_kit_falls_back_to_standard_fields_when_the_form_api_fails(client, provider, tmp_path):
    resume_id, job_id = await _ashby_setup(client, tmp_path)
    with respx.mock() as router:
        router.post(ASHBY_GRAPHQL_URL).respond(500)
        kit = await _prepare(client, resume_id, job_id)
    assert kit["status"] == "ready" and "couldn't read" in kit["coverage_note"].lower()
    assert kit["answers"]["linkedin"]["value"] == PROFILE["linkedin"]
    assert provider.calls == []


async def test_ashby_kit_skips_the_form_api_when_the_setting_is_off(client, provider, tmp_path):
    resume_id, job_id = await _ashby_setup(client, tmp_path, ashby_form_api=False)
    with respx.mock(assert_all_called=False) as router:
        route = router.post(ASHBY_GRAPHQL_URL).respond(json=json.loads(ASHBY_FIXTURE.read_text()))
        kit = await _prepare(client, resume_id, job_id)
    assert not route.called
    assert kit["coverage_note"] == "This site may ask extra questions not shown here."
