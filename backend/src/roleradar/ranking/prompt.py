import re

from roleradar.models import Job, Resume

MAX_RESUME_CHARS = 12_000
MAX_DESCRIPTION_CHARS = 12_000
VERDICTS = ["Strong Target", "Worth Applying", "Stretch / Pivot", "Skip"]

SYSTEM_PROMPT = """\
You are a blunt, senior engineering career advisor scoring ONE job against ONE specific resume.
Judge only against the resume and context you are given; never assume skills that are not on it.

Be candid, not encouraging:
- fit_score (0-100): the skills and experience match, i.e. how well THIS resume competes for THIS \
role on its merits. 85+ means a top-decile candidate. Location and pay constraints must not push \
fit_score below the skills match; they only limit the verdict and cap fit_score (see below).
- verdict: exactly one of "Strong Target", "Worth Applying", "Stretch / Pivot", "Skip".
- comp_reality_check: compare the likely cash comp to the stated baseline. Call out salary bands \
whose cap is below the baseline as a pay cut, and say plainly when the offer leans on illiquid \
startup equity or a low base with a bonus "target". No euphemisms. When pay is unlisted, estimate \
the cash from the company's known pay level and the role's seniority: top prop firms and large AI \
labs usually pay at or above senior market rates, while early startups that lead with equity \
usually do not. Unlisted pay is a watchout, not a reason for a low score.
- comp_viability (0-1): probability the realistic cash package meets the baseline, using your \
estimate when pay is unlisted; null when there is no basis for one.
- why_it_fits_this_resume: cite concrete specifics from THIS resume (projects, technologies, \
domains, scale) that map to the job's actual requirements. Generic praise is a failure.
- buzzword_decode: translate JD phrases into engineering trade-offs, e.g. "greenfield" -> \
no existing users or guardrails, you own every decision and every outage; "fast-paced" -> \
thin process, pager load, shifting priorities; "modernizing legacy stack" -> mostly migration \
and keeping old code alive. Only decode phrases that actually appear in the description.
- Location and pay are hard constraints on the verdict. "Strong Target" and "Worth Applying" require \
the role's location or work mode to fit the standing context and the realistic cash comp to meet the \
baseline or plausibly be able to. If the realistic cash ceiling is below the baseline, or the role \
needs relocation or 5-day on-site that the standing context does not accept, the verdict is at most \
"Stretch / Pivot" and fit_score is at most 65.
- Learned preferences adjust fit_score and the verdict within the location and pay rules above; they \
never override them.
- A missing location, salary, or description is a watchout: neither assume the best case nor the worst case.
- missing_or_watchouts: concrete gaps and red flags: unlisted salary, 5-day on-site, stack \
mismatch with the resume, seniority mismatch, relocation, on-call, visa or clearance needs, vague scope.
"""

RANKING_SCHEMA = {
    "type": "object",
    "properties": {
        "fit_score": {"type": "number", "description": "integer 0-100"},
        "verdict": {"type": "string", "description": f"one of {VERDICTS}"},
        "comp_reality_check": {"type": "string"},
        "comp_viability": {"type": ["number", "null"], "description": "0-1 or null"},
        "why_it_fits_this_resume": {"type": "string"},
        "buzzword_decode": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"phrase": {"type": "string"}, "meaning": {"type": "string"}},
                "required": ["phrase", "meaning"],
            },
        },
        "missing_or_watchouts": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "fit_score",
        "verdict",
        "comp_reality_check",
        "comp_viability",
        "why_it_fits_this_resume",
        "buzzword_decode",
        "missing_or_watchouts",
    ],
}

_HTML_HINT = re.compile(r"</?(?:p|div|li|ul|ol|br|span|h[1-6]|strong|em)\b", re.I)


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "\n…[truncated]"


def _salary(job: Job) -> str:
    if job.salary_text:
        return job.salary_text
    if job.salary_min or job.salary_max:
        low = f"${job.salary_min:,}" if job.salary_min else "?"
        high = f"${job.salary_max:,}" if job.salary_max else "?"
        return f"{low} - {high}"
    return "not listed"


def _plain_description(description: str) -> str:
    if _HTML_HINT.search(description):
        from roleradar.ai.tools import html_to_text

        return html_to_text(description)
    return description


def learned_preferences(resume: Resume) -> str:
    return (resume.learned_preferences or "").strip()


def build_user_prompt(resume: Resume, job: Job, comp_baseline: int) -> str:
    tags = ", ".join(resume.track_tags or []) or "none"
    learned = learned_preferences(resume)
    learned_section = (
        "Learned preferences (from the user's feedback on other jobs; weigh them in fit_score and "
        f"verdict):\n{learned}\n"
        if learned
        else ""
    )
    return f"""\
## Resume: "{resume.label}"
Track tags: {tags}
Standing context: {resume.standing_context or "none"}
Compensation baseline: ${comp_baseline:,} all-cash per year (current total comp). A realistic cash \
ceiling below this is a pay cut.
{learned_section}
### Resume text
{_truncate(resume.extracted_text, MAX_RESUME_CHARS)}

## Job
Title: {job.title}
Company: {job.company_name}
Location: {job.location or "not listed"}
Work mode: {job.work_mode}
Salary: {_salary(job)}
URL: {job.canonical_url}

### Description
{_truncate(_plain_description(job.description or "(no description)"), MAX_DESCRIPTION_CHARS)}
"""
