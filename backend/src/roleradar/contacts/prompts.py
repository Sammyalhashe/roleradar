from roleradar.models import Job, Resume
from roleradar.prep.prompts import job_prompt
from roleradar.ranking.prompt import MAX_RESUME_CHARS, _truncate

CONTACT_ROLES = ("hiring_manager", "recruiter", "team_member")
CONFIDENCES = ("high", "medium", "low")

CONTACTS_SYSTEM = f"""You find who to contact about ONE job. Use web search to identify the likely hiring
manager or team lead for this team and role, plus the technical recruiter. Use company team pages, blog
posts, conference talks and search-result snippets. Do not fetch linkedin.com pages: take LinkedIn
profile URLs from search snippets only. Only include a person you saw named in a source; give that page's
URL as source_url. Never invent people, URLs or emails. role is one of: {", ".join(CONTACT_ROLES)};
confidence is one of: {", ".join(CONFIDENCES)}. Return at most 3 people, best match first. If you find the
company's email format, give it as email_pattern (e.g. "first.last@company.com"), else null.
Respond with a single JSON object (no prose, no code fences):
{{"contacts": [{{"name": "...", "title": "...", "role": "hiring_manager", "profile_url": "https://...",
"source_url": "https://...", "confidence": "medium", "why": "..."}}], "email_pattern": null}}"""

CONTACTS_SHAPE = {
    "type": "object",
    "required": ["contacts"],
    "properties": {"contacts": {"type": "array"}},
}
CONTACTS_SCHEMA = {
    "type": "object",
    "required": ["contacts"],
    "properties": {
        "contacts": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "source_url"],
                "properties": {
                    "name": {"type": "string"},
                    "title": {"type": "string"},
                    "role": {"type": "string"},
                    "profile_url": {"type": "string"},
                    "source_url": {"type": "string"},
                    "confidence": {"type": "string"},
                    "why": {"type": "string"},
                },
            },
        },
        "email_pattern": {"type": ["string", "null"]},
    },
}

MESSAGE_SYSTEM = """You write a short follow-up message from a job applicant to a person at the company.
4 to 6 sentences: say they applied, name the role, tie one or two concrete resume specifics to it,
and end with a low-pressure ask. Plain and warm, no flattery, no placeholders like "[Name]".
Never invent experience. Take the sender's name from the resume.
Respond with a single JSON object: {"subject": "...", "body": "..."}"""

MESSAGE_SCHEMA = {
    "type": "object",
    "required": ["subject", "body"],
    "properties": {"subject": {"type": "string"}, "body": {"type": "string"}},
}


def contacts_prompt(job: Job) -> str:
    return f"Find the hiring contacts for {job.title} at {job.company_name}.\n\n{job_prompt(job)}"


def message_prompt(resume: Resume, job: Job, name: str, title: str) -> str:
    return (
        f"Recipient: {name}{f', {title}' if title else ''}\n\n{job_prompt(job)}\n\n"
        f'## Resume: "{resume.label}"\n{_truncate(resume.extracted_text, MAX_RESUME_CHARS)}'
    )
