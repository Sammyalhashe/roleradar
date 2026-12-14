from roleradar.models import Job, Ranking, Resume
from roleradar.prep.prompts import job_prompt
from roleradar.ranking.prompt import MAX_RESUME_CHARS, _truncate

MAX_SAMPLE_CHARS = 6_000

SYSTEM = """You are a cover letter writer. Write a specific, honest cover letter for THIS job from THIS
resume. Cite concrete resume specifics that map to the job's requirements. Never invent experience, employers
or numbers. Use no placeholders like "[Company]": take the candidate's name and contact details from
the resume. Aim for 250 to 400 words with no generic filler.
The standing context and fit-review hints are private background: never mention salary, compensation,
current pay, location preferences or work-mode constraints in the letter.
When a style sample is given, match its tone, structure, paragraph rhythm, sentence length and
sign-off. Never copy its sentences or its facts.
Respond with a single JSON object: {"letter": "<the full letter text>"}"""

SCHEMA = {
    "type": "object",
    "required": ["letter"],
    "properties": {"letter": {"type": "string"}},
}


def user_prompt(
    resume: Resume,
    job: Job,
    ranking: Ranking | None,
    previous_draft: str | None = None,
    instructions: str | None = None,
) -> str:
    parts = [
        f'## Resume: "{resume.label}"\nStanding context: {resume.standing_context or "none"}\n\n'
        f"{_truncate(resume.extracted_text, MAX_RESUME_CHARS)}",
        job_prompt(job),
    ]
    if ranking:
        watchouts = "\n".join(f"- {w}" for w in ranking.missing_or_watchouts) or "- (none)"
        parts.append(
            "## Hints from an earlier fit review\n"
            f"Why it fits: {ranking.why_it_fits_this_resume}\nGaps to handle honestly:\n{watchouts}"
        )
    if resume.cover_letter_sample:
        parts.append(
            "## Style sample (imitate its style only, never its content)\n"
            f"{_truncate(resume.cover_letter_sample, MAX_SAMPLE_CHARS)}"
        )
    if previous_draft and instructions:
        parts.append(f"## Previous draft\n{previous_draft}\n\nRevise this draft: {instructions}")
    elif instructions:
        parts.append(f"Notes: {instructions}")
    return "\n\n".join(parts)
