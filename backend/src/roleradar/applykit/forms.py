"""Application questions for a job: Greenhouse's documented board API, else the standard fields."""

import logging
from typing import Any
from urllib.parse import urlparse

import httpx

from roleradar.config import get_settings
from roleradar.models import Company, Job
from roleradar.schemas import ApplyOption
from roleradar.schemas import ApplyQuestion as Question
from roleradar.scrapers.util import get_json_or_none

log = logging.getLogger(__name__)

BOARD_ATS = {"greenhouse", "lever", "ashby"}
GREENHOUSE_HOSTS = {"boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io"}
STANDARD_FIELD_NAMES = {"first_name", "last_name", "email", "phone", "resume", "cover_letter"}
EXTRA_QUESTIONS_NOTE = "This site may ask extra questions not shown here."
ASHBY_UNREADABLE_NOTE = (
    "Couldn't read this job's Ashby questions; showing the standard fields. "
    "The site may ask extra questions not shown here."
)
ASHBY_ODD_FIELDS_NOTE = "Some Ashby fields had unrecognised types and are shown as text."
ASHBY_TIMEOUT_S = 10
ASHBY_QUERY = (
    "query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) "
    "{ jobPosting(organizationHostedJobsPageName: $organizationHostedJobsPageName, "
    "jobPostingId: $jobPostingId) { id title applicationForm { sections { title fieldEntries "
    "{ isRequired field } } } surveyForms { sections { fieldEntries { isRequired field } } } } }"
)
ASHBY_KINDS = {
    "String": "text",
    "Email": "text",
    "Phone": "text",
    "Location": "text",
    "Date": "text",
    "LongText": "textarea",
    "File": "file",
    "Boolean": "select",
    "ValueSelect": "select",
    "MultiValueSelect": "multiselect",
}
YES_NO = [ApplyOption(value="true", label="Yes"), ApplyOption(value="false", label="No")]
FIELD_KINDS = {
    "input_text": "text",
    "textarea": "textarea",
    "input_file": "file",
    "multi_value_single_select": "select",
    "multi_value_multi_select": "multiselect",
}


def standard_questions() -> list[Question]:
    def text(key: str, label: str, required: bool = False) -> Question:
        return Question(key=key, label=label, required=required, group="standard")

    return [
        text("first_name", "First name", True),
        text("last_name", "Last name", True),
        text("email", "Email", True),
        text("phone", "Phone"),
        text("current_company", "Current company"),
        text("linkedin", "LinkedIn profile"),
        text("github", "GitHub profile"),
        text("website", "Website or portfolio"),
        Question(key="resume", label="Resume/CV", required=True, kind="file", group="standard"),
        Question(key="cover_letter", label="Cover letter", kind="file", group="standard"),
    ]


def _parse_url(url: str) -> tuple[str, str, str] | None:
    parsed = urlparse(url)
    parts = [p for p in parsed.path.split("/") if p]
    host = (parsed.hostname or "").lower()
    if host in GREENHOUSE_HOSTS and len(parts) >= 3 and parts[1] == "jobs":
        return "greenhouse", parts[0], parts[2]
    if host == "jobs.lever.co" and len(parts) >= 2:
        return "lever", parts[0], parts[1]
    if host == "jobs.ashbyhq.com" and len(parts) >= 2:
        return "ashby", parts[0], parts[1]
    return None


def resolve_board(job: Job, company: Company | None) -> tuple[str, str, str] | None:
    if (
        company is not None
        and company.slug
        and job.external_id
        and job.source in BOARD_ATS
        and company.ats_type == job.source
    ):
        return job.source, company.slug, job.external_id
    return _parse_url(job.canonical_url)


def _options(raw: Any, value_key: str) -> list[ApplyOption]:
    return [
        ApplyOption(value=str(o[value_key]), label=str(o.get("label", o[value_key])))
        for o in raw or []
        if isinstance(o, dict) and o.get(value_key) is not None
    ]


def _question(raw: Any, group: str) -> Question | None:
    """One visible field per question; the Greenhouse extras like resume_text are dropped."""
    if not isinstance(raw, dict) or not raw.get("label"):
        return None
    for field in raw.get("fields") or []:
        kind = FIELD_KINDS.get(field.get("type")) if isinstance(field, dict) else None
        if kind is None or not field.get("name"):
            continue
        key = str(field["name"])
        return Question(
            key=key,
            label=str(raw["label"]),
            required=bool(raw.get("required")),
            kind=kind,
            options=_options(field.get("values"), "value") if kind in ("select", "multiselect") else [],
            group="standard" if group == "custom" and key in STANDARD_FIELD_NAMES else group,
        )
    return None


def _demographic(raw: Any) -> Question | None:
    if not isinstance(raw, dict) or raw.get("id") is None or not raw.get("label"):
        return None
    kind = str(raw.get("type", ""))
    options = _options(raw.get("answer_options"), "id")
    if "multi_value_multi" in kind:
        mapped = "multiselect"
    elif "single" in kind or options:
        mapped = "select"
    else:
        mapped = "text"
    return Question(
        key=f"demographic_{raw['id']}",
        label=str(raw["label"]),
        required=bool(raw.get("required")),
        kind=mapped,
        options=options if mapped != "text" else [],
        group="demographic",
    )


def _compliance(raw: Any) -> list[Question]:
    sections = raw if isinstance(raw, list) else [raw]
    found = []
    for section in sections:
        items = section.get("questions") if isinstance(section, dict) else None
        found += (
            [q for item in items if (q := _question(item, "compliance"))] if isinstance(items, list) else []
        )
    return found


def _normalise_greenhouse(body: dict[str, Any]) -> list[Question]:
    questions = [q for raw in body.get("questions") or [] if (q := _question(raw, "custom"))]
    questions += [q for raw in body.get("location_questions") or [] if (q := _question(raw, "location"))]
    demographic = body.get("demographic_questions")
    if isinstance(demographic, dict):
        questions += [q for raw in demographic.get("questions") or [] if (q := _demographic(raw))]
    if body.get("compliance"):
        questions += _compliance(body["compliance"])
    seen: set[str] = set()
    unique = []
    for question in questions:
        if question.key not in seen:
            seen.add(question.key)
            unique.append(question)
    return unique


def _apply_url(job: Job, ats: str | None) -> str:
    suffix = {"lever": "/apply", "ashby": "/application"}.get(ats or "")
    if suffix is None:
        return job.canonical_url
    parsed = urlparse(job.canonical_url)
    path = parsed.path.rstrip("/")
    return parsed._replace(
        path=path if path.endswith(suffix) else path + suffix, query="", fragment=""
    ).geturl()


async def _greenhouse_questions(client: httpx.AsyncClient, slug: str, job_id: str) -> list[Question] | None:
    base = get_settings().greenhouse_base.rstrip("/")
    try:
        body = await get_json_or_none(client, f"{base}/v1/boards/{slug}/jobs/{job_id}?questions=true")
        questions = _normalise_greenhouse(body) if isinstance(body, dict) else []
    except (httpx.HTTPError, ValueError):
        log.warning("greenhouse questions for %s/%s unavailable", slug, job_id, exc_info=True)
        return None
    return questions or None


def _ashby_question(entry: Any, group: str) -> tuple[Question, bool] | None:
    """The question and whether its Ashby field type was unrecognised."""
    field = entry["field"]
    if not field.get("path") or not field.get("title"):
        return None
    ashby_type = field.get("type")
    kind = ASHBY_KINDS.get(ashby_type, "text")
    if kind == "select" and ashby_type == "Boolean":
        options = YES_NO
    else:
        options = (
            _options(field.get("selectableValues"), "value") if kind in ("select", "multiselect") else []
        )
    path = str(field["path"])
    question = Question(
        key=path,
        label=str(field["title"]),
        required=bool(entry.get("isRequired")),
        kind=kind,
        options=options,
        group="standard" if group == "custom" and path.startswith("_systemfield_") else group,
    )
    return question, ashby_type not in ASHBY_KINDS


def _ashby_forms(body: Any) -> tuple[list[Question], bool]:
    posting = body["data"]["jobPosting"]
    sections = [("custom", s) for s in posting["applicationForm"]["sections"]]
    sections += [("demographic", s) for form in posting.get("surveyForms") or [] for s in form["sections"]]
    questions: list[Question] = []
    seen: set[str] = set()
    odd = False
    for group, section in sections:
        for entry in section["fieldEntries"]:
            parsed = _ashby_question(entry, group)
            if parsed and parsed[0].key not in seen:
                seen.add(parsed[0].key)
                questions.append(parsed[0])
                odd = odd or parsed[1]
    return questions, odd


async def _ashby_questions(
    client: httpx.AsyncClient, slug: str, job_id: str
) -> tuple[list[Question], bool] | None:
    url = f"{get_settings().ashby_jobs_base.rstrip('/')}/api/non-user-graphql?op=ApiJobPosting"
    payload = {
        "operationName": "ApiJobPosting",
        "variables": {"organizationHostedJobsPageName": slug, "jobPostingId": job_id},
        "query": ASHBY_QUERY,
    }
    try:
        response = await client.post(url, json=payload, timeout=ASHBY_TIMEOUT_S)
        response.raise_for_status()
        body = response.json()
        if body.get("errors"):
            raise ValueError(f"GraphQL errors: {body['errors']}")
        questions, odd = _ashby_forms(body)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        log.warning("ashby questions for %s/%s unavailable", slug, job_id, exc_info=True)
        return None
    return (questions, odd) if questions else None


async def fetch_questions(
    client: httpx.AsyncClient, job: Job, company: Company | None, ashby_form_api: bool = True
) -> tuple[list[Question], str, str | None]:
    board = resolve_board(job, company)
    ats = board[0] if board else None
    apply_url = _apply_url(job, ats)
    if board and ats == "greenhouse":
        questions = await _greenhouse_questions(client, board[1], board[2])
        if questions:
            return questions, apply_url, None
    elif board and ats == "ashby" and ashby_form_api:
        read = await _ashby_questions(client, board[1], board[2])
        if read:
            return read[0], apply_url, ASHBY_ODD_FIELDS_NOTE if read[1] else None
        return standard_questions(), apply_url, ASHBY_UNREADABLE_NOTE
    return standard_questions(), apply_url, EXTRA_QUESTIONS_NOTE
