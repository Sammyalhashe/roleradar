"""Deterministic offline stand-ins for the ATS boards and the LLM vendor, served by one Starlette app."""

import html
import json
import re
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import jwt
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

API_KEY = "e2e-key"
MODEL = "mock-model"
VERDICTS = (("Strong Target", 80), ("Worth Applying", 60), ("Stretch / Pivot", 40), ("Skip", 0))
SCORING_VOCABULARY = (
    r"c\+\+",
    "lock free",
    "kernel bypass",
    "market data",
    "latency",
    "trading",
    "fpga",
    "rust",
    "solana",
    "validator",
    "consensus",
    "blockchain",
    "crypto",
    "defi",
)
DISCOVERED_TITLE = "Platform Engineer"
DISCOVERED_COMPANY = "Discovery Co"
PREP_COMPANY, PREP_COMPANY_SLUG = "Mock HFT", "mock-hft"
PREP_CONCEPT = "C++ memory model"
CONTACT_NAME = "Dana Lee"
CONTACT_TITLE = "Engineering Manager, Trading"
CONTACT_MESSAGE = "Hello Dana, I applied for the role last week."
PREP_QUESTION = "Design a market data feed handler"
PREP_FOCUS_ACTION = "Ask about the comp band early"
PREFERENCES_NOTE = "- Avoid pure sales-engineering roles"
COVER_LETTER_TEXT = "Dear Mock HFT,\n\nI have built kernel bypass gateways.\n\nSincerely,\nAlex Trader"
APPLY_KIT_ESSAY = "I want to build fast gateways at Mock HFT."
ACCESS_AUD = "e2e-access-aud"
ACCESS_SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
APPLY_KIT_GENDER_OPTIONS = (("8001", "Male"), ("8002", "Female"), ("8003", "Decline To Self Identify"))
LEETCODE_LIQUIDSLR_CSV = (
    "Difficulty,Title,Frequency,Acceptance Rate,Link,Topics\n"
    'MEDIUM,LRU Cache,88.0,0.4,https://leetcode.com/problems/lru-cache,"Design, Hash Table"\n'
)
LEETCODE_SNEHASISHROY_CSV = (
    "ID,URL,Title,Difficulty,Acceptance %,Frequency %\n"
    "1,https://leetcode.com/problems/two-sum/,Two Sum,Easy,50.0%,40.0%\n"
)


# Ranking skips postings under 200 characters, and this text must add no scoring vocabulary.
DESCRIPTION_FILLER = (
    " Our team ships weekly, reviews every change together, and values clear writing, ownership and "
    "a calm on-call rotation. We hire carefully and mentor generously."
)


@dataclass(frozen=True)
class MockJob:
    slug: str
    title: str
    body: str
    location: str = "New York, NY"

    @property
    def description(self) -> str:
        return self.body + DESCRIPTION_FILLER


GREENHOUSE_SLUG, ASHBY_SLUG, LEVER_SLUG = "mockhft", "mockchain", "mockfund"

JOBS = {
    GREENHOUSE_SLUG: [
        MockJob(
            "gh-1",
            "Senior C++ Low-Latency Trading Engineer",
            "Build C++20 trading systems: lock-free queues, kernel bypass networking, market data "
            "handlers. Latency is everything in our trading stack. C++ expertise required.",
        ),
        MockJob(
            "gh-2",
            "Market Data Feed Handler Engineer",
            "Own the C++ market data pipeline with FPGA offload and tight latency budgets.",
        ),
        MockJob(
            "gh-3",
            "Software Engineer Intern",
            "Summer internship on our C++ trading platform: market data, latency, lock-free code.",
        ),
    ],
    ASHBY_SLUG: [
        MockJob(
            "ab-1",
            "Senior Rust Engineer, Solana Validator",
            "Harden our Solana validator in Rust. Consensus, blockchain networking, crypto "
            "primitives and validator performance. Rust everywhere.",
            "Remote",
        ),
        MockJob(
            "ab-2",
            "Blockchain Consensus Engineer",
            "Design consensus protocols for our blockchain. Some Rust.",
            "Remote",
        ),
    ],
    LEVER_SLUG: [
        MockJob(
            "lv-1",
            "Rust Infrastructure Engineer, DeFi",
            "Rust services powering DeFi settlement and crypto custody infrastructure.",
            "Remote",
        ),
        MockJob(
            "lv-2",
            "Quant Developer, Low-Latency Execution",
            "C++ execution engine for systematic trading with strict latency targets.",
        ),
    ],
}


def _terms_in(text: str) -> dict[str, int]:
    normalized = re.sub(r"[-_/]", " ", text.lower())
    normalized = re.sub(r"c\+\+\d*", "c++", normalized)
    return {t: n for t in SCORING_VOCABULARY if (n := len(re.findall(rf"\b{t}(?!\w)", normalized)))}


def score_fit(resume_text: str, job_text: str) -> tuple[int, list[str]]:
    resume_terms, job_terms = _terms_in(resume_text), _terms_in(job_text)
    shared = {t: min(job_terms[t], 2) for t in job_terms if t in resume_terms}
    return min(97, 25 + 9 * sum(shared.values())), sorted(t.replace("\\", "") for t in shared)


REVIEW_SCORE_DROP = 20


def verdict_for(score: int) -> str:
    return next(name for name, floor in VERDICTS if score >= floor)


@dataclass
class LLMCall:
    kind: str
    authorization: str | None
    payload: dict[str, Any]
    resume_label: str | None = None
    resume_text: str | None = None
    job_title: str | None = None


@dataclass
class MockWorld:
    url: str = ""
    llm_calls: list[LLMCall] = field(default_factory=list)
    ats_paths: list[str] = field(default_factory=list)

    def calls_of(self, kind: str) -> list[LLMCall]:
        return [c for c in self.llm_calls if c.kind == kind]


def _ranking_reply(user_prompt: str) -> tuple[LLMCall, dict[str, Any]]:
    label = re.search(r'## Resume: "(.*)"', user_prompt).group(1)
    resume_text = user_prompt.split("### Resume text\n", 1)[1].split("\n\n## Job\n", 1)[0]
    job_block = user_prompt.split("\n## Job\n", 1)[1]
    title = re.search(r"^Title: (.*)$", job_block, re.M).group(1)
    score, matched = score_fit(resume_text, job_block)
    reviewing = "## First-pass assessment" in user_prompt
    if reviewing:
        score = max(0, score - REVIEW_SCORE_DROP)
    result = {
        "fit_score": score,
        "verdict": verdict_for(score),
        "comp_reality_check": f"Mock comp check for {title}: salary not listed, assume base below baseline.",
        "comp_viability": 0.5,
        "why_it_fits_this_resume": (
            f'Your "{label}" resume overlaps this role on: {", ".join(matched) or "nothing relevant"}.'
        ),
        "buzzword_decode": [{"phrase": "fast-paced", "meaning": "thin process and pager load"}],
        "missing_or_watchouts": ["Salary not listed"],
    }
    call = LLMCall("review" if reviewing else "ranking", None, {}, label, resume_text, title)
    return call, result


def _discovery_reply(messages: list[dict[str, Any]], base_url: str) -> dict[str, Any]:
    if not any(m.get("role") == "tool" for m in messages):
        arguments = json.dumps({"provider": "greenhouse", "slug": GREENHOUSE_SLUG})
        probe = {"name": "probe_ats_board", "arguments": arguments}
        call = {"id": "call-1", "type": "function", "function": probe}
        return {"role": "assistant", "content": None, "tool_calls": [call]}
    found = {
        "roles": [
            {
                "company": DISCOVERED_COMPANY,
                "title": DISCOVERED_TITLE,
                "url": f"{base_url}/discovered/platform-engineer",
                "location": "Remote",
                "why": "Open role found by probing a mock board." + DESCRIPTION_FILLER,
            }
        ],
        "boards": [],
    }
    return {"role": "assistant", "content": json.dumps(found)}


def _prep_reply(system: str, base_url: str) -> tuple[str, dict[str, Any]] | None:
    if "interview concept checklist" in system:
        return "prep_concepts", {
            "concepts": [
                {"concept": PREP_CONCEPT, "why": "Lock-free queues in the posting", "priority": "core"}
            ]
        }
    if "interview question researcher" in system:
        question = {
            "question": PREP_QUESTION,
            "kind": "system_design",
            "source_url": f"{base_url}/reports/1",
            "source_title": "Onsite report",
        }
        return "prep_questions", {"questions": [question]}
    if "interview focus coach" in system:
        return "prep_focus", {
            "focus": [{"concept": "Compensation", "why": "Salary not listed", "action": PREP_FOCUS_ACTION}]
        }
    return None


def _contacts_reply(system: str, base_url: str) -> tuple[str, dict[str, Any]] | None:
    if "You find who to contact" in system:
        person = {
            "name": CONTACT_NAME,
            "title": CONTACT_TITLE,
            "role": "hiring_manager",
            "profile_url": "https://www.linkedin.com/in/dana-lee",
            "source_url": f"{base_url}/team",
            "confidence": "medium",
            "why": "Leads the trading platform team",
        }
        return "contacts", {"contacts": [person], "email_pattern": "first.last@acme.example"}
    if "follow-up message from a job applicant" in system:
        return "contact_message", {"subject": "Following up", "body": CONTACT_MESSAGE}
    return None


def _chat_reply(world: MockWorld, authorization: str | None, payload: dict[str, Any]) -> dict[str, Any]:
    messages = payload.get("messages", [])
    system = next((m["content"] for m in messages if m["role"] == "system"), "")
    if "scoring ONE job" in system:
        user = next(m["content"] for m in messages if m["role"] == "user")
        call, result = _ranking_reply(user)
        call.authorization, call.payload = authorization, payload
        world.llm_calls.append(call)
        message = {"role": "assistant", "content": json.dumps(result)}
    elif "durable job preferences" in system:
        world.llm_calls.append(LLMCall("preferences", authorization, payload))
        message = {"role": "assistant", "content": json.dumps({"preferences": PREFERENCES_NOTE})}
    elif "job-discovery agent" in system:
        world.llm_calls.append(LLMCall("discovery", authorization, payload))
        message = _discovery_reply(messages, world.url)
    elif "cover letter writer" in system:
        world.llm_calls.append(LLMCall("cover_letter", authorization, payload))
        message = {"role": "assistant", "content": json.dumps({"letter": COVER_LETTER_TEXT})}
    elif "application assistant" in system:
        world.llm_calls.append(LLMCall("apply_kit", authorization, payload))
        answers = [
            {"key": "question_5001", "value": APPLY_KIT_ESSAY, "confidence": "high", "note": ""},
            {"key": "question_5002", "value": "1", "confidence": "low", "note": "Check this one"},
        ]
        message = {"role": "assistant", "content": json.dumps({"answers": answers})}
    elif prep := _prep_reply(system, world.url):
        kind, result = prep
        world.llm_calls.append(LLMCall(kind, authorization, payload))
        message = {"role": "assistant", "content": json.dumps(result)}
    elif contacts := _contacts_reply(system, world.url):
        kind, result = contacts
        world.llm_calls.append(LLMCall(kind, authorization, payload))
        message = {"role": "assistant", "content": json.dumps(result)}
    else:
        world.llm_calls.append(LLMCall("other", authorization, payload))
        message = {"role": "assistant", "content": "{}"}
    return {
        "id": "chatcmpl-e2e",
        "object": "chat.completion",
        "choices": [{"index": 0, "message": message}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
    }


def _greenhouse_body(slug: str) -> dict[str, Any]:
    return {
        "jobs": [
            {
                "id": index,
                "title": job.title,
                "updated_at": "2026-12-01T10:00:00-05:00",
                "location": {"name": job.location},
                "absolute_url": f"https://boards.greenhouse.io/{slug}/jobs/{index}",
                "content": html.escape(f"<p>{job.description}</p>"),
                "metadata": None,
            }
            for index, job in enumerate(JOBS[slug], start=4000)
        ]
    }


def _greenhouse_job_body(slug: str, job_id: int) -> dict[str, Any]:
    def text_field(name: str, label: str, required: bool, kind: str = "input_text") -> dict[str, Any]:
        return {"label": label, "required": required, "fields": [{"name": name, "type": kind, "values": []}]}

    yes_no = [{"value": 1, "label": "Yes"}, {"value": 0, "label": "No"}]
    gender = [
        {"id": int(value), "label": label, "free_form": False} for value, label in APPLY_KIT_GENDER_OPTIONS
    ]
    return {
        "id": job_id,
        "title": JOBS[slug][job_id - 4000].title,
        "absolute_url": f"https://boards.greenhouse.io/{slug}/jobs/{job_id}",
        "questions": [
            text_field("first_name", "First Name", True),
            text_field("last_name", "Last Name", True),
            text_field("email", "Email", True),
            text_field("phone", "Phone", False),
            text_field("resume", "Resume/CV", True, "input_file"),
            text_field("question_5001", "Why do you want to work here?", True, "textarea"),
            {
                "label": "Are you legally authorized to work in the United States?",
                "required": True,
                "fields": [{"name": "question_5002", "type": "multi_value_single_select", "values": yes_no}],
            },
            {
                "label": "I acknowledge the arbitration agreement",
                "required": True,
                "fields": [
                    {
                        "name": "question_5003",
                        "type": "multi_value_multi_select",
                        "values": [{"value": 1, "label": "I acknowledge"}],
                    }
                ],
            },
        ],
        "location_questions": [],
        "demographic_questions": {
            "header": "Voluntary self-identification",
            "description": "",
            "questions": [
                {
                    "id": 7001,
                    "label": "Gender",
                    "required": False,
                    "type": "multi_value_single_select",
                    "answer_options": gender,
                }
            ],
        },
    }


def _ashby_graphql_body(job_id: str) -> dict[str, Any]:
    def entry(kind: str, path: str, title: str, required: bool = False, **extra: Any) -> dict[str, Any]:
        return {"isRequired": required, "field": {"type": kind, "path": path, "title": title, **extra}}

    veteran = [
        {"label": "I am not a protected veteran", "value": "v1"},
        {"label": "I decline to self-identify", "value": "v3"},
    ]
    ack = [{"label": "I acknowledge", "value": "ack"}]
    return {
        "data": {
            "jobPosting": {
                "id": job_id,
                "title": "Mock",
                "applicationForm": {
                    "sections": [
                        {
                            "title": None,
                            "fieldEntries": [
                                entry("String", "_systemfield_name", "Name", True),
                                entry("Email", "_systemfield_email", "Email", True),
                                entry("File", "_systemfield_resume", "Resume", True),
                                entry("LongText", "ashby-why", "Why this role?", True),
                                entry(
                                    "MultiValueSelect",
                                    "ashby-ack",
                                    "I acknowledge the arbitration agreement",
                                    True,
                                    selectableValues=ack,
                                ),
                            ],
                        }
                    ]
                },
                "surveyForms": [
                    {
                        "sections": [
                            {
                                "fieldEntries": [
                                    entry(
                                        "ValueSelect", "ashby-vet", "Veteran Status", selectableValues=veteran
                                    )
                                ]
                            }
                        ]
                    }
                ],
            }
        }
    }


def _ashby_body(slug: str) -> dict[str, Any]:
    return {
        "apiVersion": "1",
        "jobs": [
            {
                "id": job.slug,
                "title": job.title,
                "location": job.location,
                "isRemote": True,
                "workplaceType": "Remote",
                "isListed": True,
                "publishedAt": "2026-12-01T12:00:00.000+00:00",
                "jobUrl": f"https://jobs.ashbyhq.com/{slug}/{job.slug}",
                "descriptionHtml": f"<p>{job.description}</p>",
                "compensation": {"compensationTierSummary": None},
            }
            for job in JOBS[slug]
        ],
    }


def _lever_body(slug: str) -> list[dict[str, Any]]:
    return [
        {
            "id": job.slug,
            "text": job.title,
            "hostedUrl": f"https://jobs.lever.co/{slug}/{job.slug}",
            "createdAt": 1764600000000,
            "categories": {"location": job.location},
            "workplaceType": "remote",
            "descriptionPlain": job.description,
            "lists": [],
        }
        for job in JOBS[slug]
    ]


RESUME_PAGE_PDFS = {
    "systems.pdf": ["Web Systems", "Low-latency C++20 engineer, kernel bypass networking"],
    "quant.pdf": ["Web Quant", "Quant developer, options pricing and market data"],
}


def _make_pdf(lines: list[str]) -> bytes:
    from io import BytesIO

    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    buf = BytesIO()
    pdf = canvas.Canvas(buf, pagesize=letter)
    for offset, line in enumerate(lines):
        pdf.drawString(72, 720 - 18 * offset, line)
    pdf.save()
    return buf.getvalue()


def access_token(issuer: str, email: str) -> str:
    """A Cloudflare Access assertion signed by the key the mock serves at /cdn-cgi/access/certs."""
    claims = {"email": email, "aud": ACCESS_AUD, "iss": issuer, "exp": int(time.time()) + 3600}
    return jwt.encode(claims, ACCESS_SIGNING_KEY, algorithm="RS256", headers={"kid": "e2e"})


def build_app(world: MockWorld) -> Starlette:
    def board_route(expected_slugs: set[str], render):
        async def handler(request: Request) -> JSONResponse:
            world.ats_paths.append(request.url.path)
            slug = request.path_params["slug"]
            if slug not in expected_slugs:
                return JSONResponse({"error": "not found"}, 404)
            return JSONResponse(render(slug))

        return handler

    async def greenhouse_job(request: Request) -> JSONResponse:
        world.ats_paths.append(request.url.path)
        slug, raw_id = request.path_params["slug"], request.path_params["job_id"]
        index = int(raw_id) - 4000 if raw_id.isdigit() else -1
        if slug != GREENHOUSE_SLUG or not 0 <= index < len(JOBS[slug]):
            return JSONResponse({"error": "not found"}, 404)
        body = _greenhouse_job_body(slug, int(raw_id))
        if request.query_params.get("questions") != "true":
            body = {k: v for k, v in body.items() if k in ("id", "title", "absolute_url")}
        return JSONResponse(body)

    async def ashby_graphql(request: Request) -> JSONResponse:
        world.ats_paths.append(request.url.path)
        variables = (await request.json()).get("variables", {})
        known = {job.slug for job in JOBS[ASHBY_SLUG]}
        if (
            variables.get("organizationHostedJobsPageName") != ASHBY_SLUG
            or variables.get("jobPostingId") not in known
        ):
            return JSONResponse({"data": {"jobPosting": None}})
        return JSONResponse(_ashby_graphql_body(variables["jobPostingId"]))

    async def list_models(request: Request) -> JSONResponse:
        if request.headers.get("authorization") != f"Bearer {API_KEY}":
            return JSONResponse({"error": {"message": "invalid api key"}}, 401)
        return JSONResponse({"object": "list", "data": [{"id": MODEL, "object": "model"}]})

    async def chat_completions(request: Request) -> JSONResponse:
        authorization = request.headers.get("authorization")
        if authorization != f"Bearer {API_KEY}":
            return JSONResponse({"error": {"message": "invalid api key"}}, 401)
        return JSONResponse(_chat_reply(world, authorization, await request.json()))

    async def resume_page(request: Request) -> HTMLResponse:
        embeds = "".join(f'<embed src="{name}" type="application/pdf">' for name in RESUME_PAGE_PDFS)
        return HTMLResponse(f'<html><body><h1>Resume</h1>{embeds}<a href="systems.pdf">PDF</a></body></html>')

    async def resume_pdf(request: Request) -> Response:
        lines = RESUME_PAGE_PDFS.get(request.path_params["name"])
        if lines is None:
            return Response(status_code=404)
        return Response(_make_pdf(lines), media_type="application/pdf")

    async def access_certs(request: Request) -> JSONResponse:
        public = jwt.algorithms.RSAAlgorithm.to_jwk(ACCESS_SIGNING_KEY.public_key(), as_dict=True)
        return JSONResponse({"keys": [{**public, "kid": "e2e", "alg": "RS256", "use": "sig"}]})

    def leetcode_route(folder: str, body: str):
        async def handler(request: Request) -> Response:
            if request.path_params["folder"] != folder:
                return Response(status_code=404)
            return Response(body, media_type="text/csv")

        return handler

    return Starlette(
        routes=[
            Route(
                "/leetcode/liquidslr/{folder}/5. All.csv",
                leetcode_route(PREP_COMPANY, LEETCODE_LIQUIDSLR_CSV),
            ),
            Route(
                "/leetcode/snehasishroy/{folder}/all.csv",
                leetcode_route(PREP_COMPANY_SLUG, LEETCODE_SNEHASISHROY_CSV),
            ),
            Route("/cdn-cgi/access/certs", access_certs),
            Route("/cv/", resume_page),
            Route("/cv/{name}", resume_pdf),
            Route("/v1/boards/{slug}/jobs", board_route({GREENHOUSE_SLUG}, _greenhouse_body)),
            Route("/v1/boards/{slug}/jobs/{job_id}", greenhouse_job),
            Route("/posting-api/job-board/{slug}", board_route({ASHBY_SLUG}, _ashby_body)),
            Route("/v0/postings/{slug}", board_route({LEVER_SLUG}, _lever_body)),
            Route("/api/non-user-graphql", ashby_graphql, methods=["POST"]),
            Route("/v1/models", list_models),
            Route("/v1/chat/completions", chat_completions, methods=["POST"]),
        ]
    )


@contextmanager
def running_mock_world() -> Iterator[MockWorld]:
    world = MockWorld()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    world.url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(build_app(world), log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("mock server failed to start")
        time.sleep(0.01)
    try:
        yield world
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
