from roleradar.models import Job, Resume
from roleradar.ranking.prompt import _plain_description, _truncate

MAX_DESCRIPTION_CHARS = 10_000
MAX_RESUME_CHARS = 6_000
QUESTION_KINDS = ("coding", "system_design", "behavioral", "domain", "probability")

CONCEPTS_SYSTEM = """You build an interview concept checklist for ONE job posting.
List the technical concepts a strong candidate should be ready to discuss or whiteboard for THIS role,
inferred from the description, the company's domain and the seniority. Be specific (e.g. "C++ memory
model and std::atomic orderings", not "C++"). "why" ties each concept to something in the posting.
priority is "core" for must-know topics and "useful" for nice-to-have. At most 12 items."""

CONCEPTS_SCHEMA = {
    "type": "object",
    "required": ["concepts"],
    "properties": {
        "concepts": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["concept", "why", "priority"],
                "properties": {
                    "concept": {"type": "string"},
                    "why": {"type": "string"},
                    "priority": {"type": "string", "enum": ["core", "useful"]},
                },
            },
        }
    },
}

QUESTIONS_SYSTEM = f"""You are an interview question researcher. Use web search to find REPORTED interview
questions for the given company and role: interview-experience posts on LeetCode Discuss, Blind
(teamblind.com), Reddit, Glassdoor and GeeksforGeeks. Only include a question if you read it in a
source; give that page's URL as source_url and its title as source_title. Never invent URLs or
questions. If reports for this exact role are scarce, include questions reported for this company's
closely related engineering roles. kind is one of: {", ".join(QUESTION_KINDS)}. Return at most 15
questions, most relevant to this role first.
Respond with a single JSON object (no prose, no code fences):
{{"questions": [{{"question": "...", "kind": "coding", "source_url": "https://...",
"source_title": "..."}}]}}"""

QUESTIONS_SCHEMA = {
    "type": "object",
    "required": ["questions"],
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["question", "kind", "source_url"],
                "properties": {
                    "question": {"type": "string"},
                    "kind": {"type": "string"},
                    "source_url": {"type": "string"},
                    "source_title": {"type": "string"},
                },
            },
        }
    },
}
QUESTIONS_SHAPE = {
    "type": "object",
    "required": ["questions"],
    "properties": {"questions": {"type": "array"}},
}

FOCUS_SYSTEM = """You are an interview focus coach. Given one candidate resume, the gaps a reviewer
found between that resume and a job, and the job's concept checklist, pick the 3 to 6 concepts this
candidate should prioritize. "why" names the specific gap; "action" is one concrete study step
(a topic to drill, a small project, a question to rehearse)."""

FOCUS_SCHEMA = {
    "type": "object",
    "required": ["focus"],
    "properties": {
        "focus": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["concept", "why", "action"],
                "properties": {
                    "concept": {"type": "string"},
                    "why": {"type": "string"},
                    "action": {"type": "string"},
                },
            },
        }
    },
}


def job_prompt(job: Job) -> str:
    return (
        f"## Job\nTitle: {job.title}\nCompany: {job.company_name}\nLocation: {job.location or 'not listed'}\n"
        f"URL: {job.canonical_url}\n\n### Description\n"
        f"{_truncate(_plain_description(job.description or ''), MAX_DESCRIPTION_CHARS) or '(no description)'}"
    )


def questions_prompt(job: Job) -> str:
    return f"Find reported interview questions for {job.title} at {job.company_name}.\n\n{job_prompt(job)}"


def focus_prompt(resume: Resume, job: Job, watchouts: list[str], concepts: list[dict]) -> str:
    gaps = "\n".join(f"- {w}" for w in watchouts) or "- (none recorded)"
    checklist = "\n".join(f"- {c['concept']} ({c['priority']}): {c['why']}" for c in concepts) or "- (none)"
    return (
        f"## Job: {job.title} at {job.company_name}\n\n### Gaps found for this resume\n{gaps}\n\n"
        f"### Concept checklist\n{checklist}\n\n"
        f'## Resume: "{resume.label}"\n{_truncate(resume.extracted_text, MAX_RESUME_CHARS)}'
    )
