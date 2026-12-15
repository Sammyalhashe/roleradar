import re

from roleradar.models import Job, Ranking, Resume
from roleradar.prep.prompts import job_prompt
from roleradar.ranking.prompt import MAX_RESUME_CHARS, _truncate
from roleradar.schemas import ApplicantProfile, ApplyQuestion

SYSTEM = """You are an application assistant. Draft answers to a job application's questions for THIS
candidate, using only the resume and the profile facts given. Never invent facts, dates, employers or numbers.
For a select or multiselect question, answer only with a value from its options list.
If the profile does not answer a factual question (dates, clearance, salary when none is given), leave the
value empty, set confidence to low and say what is missing in the note.
Essay answers are concrete, drawn from the resume, and under about 150 words unless the question says
otherwise. Never mention the candidate's current pay; give a salary figure only when a question asks for
expected salary and the profile has one.
Respond with a single JSON object:
{"answers": [{"key": "<question key>", "value": "<answer>", "values": ["<option values>"],
"confidence": "high" or "low", "note": "<why unsure, or empty>"}]}
Use "value" for every question except multiselect, which uses "values" (and an empty "value")."""

SCHEMA = {
    "type": "object",
    "required": ["answers"],
    "properties": {
        "answers": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["key", "value", "confidence", "note"],
                "properties": {
                    "key": {"type": "string"},
                    "value": {"type": "string"},
                    "values": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "string", "enum": ["high", "low"]},
                    "note": {"type": "string"},
                },
            },
        }
    },
}

EMAIL_PATTERN = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_PATTERN = re.compile(r"\+?\d[\d\s().-]{7,}\d")


def scrub_contact_details(text: str, profile: ApplicantProfile) -> str:
    """Remove emails and phone numbers: the resume carries them and the AI must never see them."""
    for literal in (profile.email.strip(), profile.phone.strip()):
        if literal:
            text = text.replace(literal, "")
    return PHONE_PATTERN.sub("", EMAIL_PATTERN.sub("", text))


def _yes_no(value: bool | None) -> str:
    return "not specified" if value is None else "yes" if value else "no"


def _profile_facts(profile: ApplicantProfile) -> str:
    lines = [
        f"Work authorisation (US): {profile.work_authorization_us or 'not specified'}",
        f"Work authorisation (Canada): {profile.work_authorization_canada or 'not specified'}",
        f"Requires sponsorship (US): {_yes_no(profile.requires_sponsorship_us)}",
        f"Requires sponsorship (Canada): {_yes_no(profile.requires_sponsorship_canada)}",
        f"Willing to relocate: {_yes_no(profile.willing_to_relocate)}",
        f"Notice period or earliest start: {profile.notice_period or 'not specified'}",
        f"Salary expectation: {profile.salary_expectation or 'not specified'}",
        f"How they heard about us: {profile.how_did_you_hear or 'not specified'}",
    ]
    answered = [a for a in profile.standard_answers if a.question.strip() and a.answer.strip()]
    if answered:
        lines.append("Standing answers:")
        lines += [f"- Q: {a.question}\n  A: {a.answer}" for a in answered]
    return "\n".join(lines)


def _question_block(question: ApplyQuestion) -> str:
    head = f"- key: {question.key}\n  label: {question.label}\n  kind: {question.kind}"
    head += f"\n  required: {'yes' if question.required else 'no'}"
    if question.options:
        options = "; ".join(f"{o.value} = {o.label}" for o in question.options)
        head += f"\n  options (value = label): {options}"
    return head


def user_prompt(
    resume: Resume,
    job: Job,
    ranking: Ranking | None,
    profile: ApplicantProfile,
    questions: list[ApplyQuestion],
) -> str:
    parts = [
        f'## Resume: "{resume.label}"\n{_truncate(resume.extracted_text, MAX_RESUME_CHARS)}',
        f"## Profile facts\n{_profile_facts(profile)}",
        job_prompt(job),
    ]
    if ranking:
        watchouts = "\n".join(f"- {w}" for w in ranking.missing_or_watchouts) or "- (none)"
        parts.append(
            "## Hints from an earlier fit review\n"
            f"Why it fits: {ranking.why_it_fits_this_resume}\nGaps to handle honestly:\n{watchouts}"
        )
    parts.append("## Questions to answer\n" + "\n".join(_question_block(q) for q in questions))
    return scrub_contact_details("\n\n".join(parts), profile)
