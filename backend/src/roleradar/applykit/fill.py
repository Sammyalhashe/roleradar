"""Answers drafted in code: contact details and EEO answers never go through the AI."""

import re
from collections.abc import Callable
from typing import Any

from roleradar.schemas import ApplicantProfile, ApplyAnswer, ApplyOption, ApplyQuestion

NEEDS_PROFILE = "Add this to your applicant profile"
NO_MATCHING_OPTION = "No option matched your profile answer"
TICK_YOURSELF = "Read and tick this yourself"
NEEDS_PROVIDER = "Needs an AI provider; none is configured"
REQUIRED_BLANK = "Required: needs your answer"

ContactGetter = Callable[[ApplicantProfile], str]


def _location(profile: ApplicantProfile) -> str:
    return profile.location


CONTACT_RULES: list[tuple[re.Pattern[str], ContactGetter]] = [
    (re.compile(r"\bpreferred (first )?name\b"), lambda p: p.preferred_name),
    (re.compile(r"\b(first|given) name\b"), lambda p: p.first_name),
    (re.compile(r"\b(last|family) ?name\b|\bsurname\b"), lambda p: p.last_name),
    (re.compile(r"\bfull name\b|^name$"), lambda p: f"{p.first_name} {p.last_name}".strip()),
    (re.compile(r"e-?mail"), lambda p: p.email),
    (re.compile(r"phone|mobile|\bcell\b"), lambda p: p.phone),
    (re.compile(r"linkedin"), lambda p: p.linkedin),
    (re.compile(r"github"), lambda p: p.github),
    (re.compile(r"website|portfolio|personal (site|page)"), lambda p: p.website),
    (re.compile(r"current (company|employer)"), lambda p: p.current_company),
    (re.compile(r"current (job )?title|current role"), lambda p: p.current_title),
    (re.compile(r"pronoun"), lambda p: p.pronouns),
    (re.compile(r"^(current )?(city|location)\b|\(city\)"), _location),
]
EEO_RULES: list[tuple[re.Pattern[str], ContactGetter]] = [
    (re.compile(r"hispanic|latino|latinx"), lambda p: p.eeo_hispanic_latino),
    (re.compile(r"\bgender\b|\bsex\b"), lambda p: p.eeo_gender),
    (re.compile(r"\brace\b|ethnic"), lambda p: p.eeo_race_ethnicity),
    (re.compile(r"veteran"), lambda p: p.eeo_veteran_status),
    (re.compile(r"disab"), lambda p: p.eeo_disability_status),
]
LEGAL = re.compile(
    r"acknowledg|\bcertify\b|\bi (confirm|agree|consent|attest)\b|\bconsent|arbitrat|\battest"
    r"|privacy (policy|notice|statement)|data[- ]processing"
    r"|authori[sz]\w*\b.*\bbackground|\bbackground\b.*\bauthori[sz]"
)
DECLINE = re.compile(r"decline|prefer not|rather not|(?:don['’]?t|do not) (?:wish|want)")
STOPWORDS = {"i", "am", "a", "an", "the", "of", "to", "or", "and", "as", "have", "has", "been"}
MIN_OVERLAP = 0.5


def _tokens(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).split()


def _score(answer: str, label: str) -> float:
    a_all, l_all = _tokens(answer), _tokens(label)
    if a_all == l_all:
        return 3.0
    a_padded, l_padded = f" {' '.join(a_all)} ", f" {' '.join(l_all)} "
    if a_padded in l_padded or l_padded in a_padded:
        return 2.0 + min(len(a_all), len(l_all)) / max(len(a_all), len(l_all))
    a_set, l_set = set(a_all) - STOPWORDS, set(l_all) - STOPWORDS
    overlap = len(a_set & l_set) / len(a_set | l_set) if a_set | l_set else 0.0
    return overlap if overlap >= MIN_OVERLAP else 0.0


def match_option(answer: str, options: list[ApplyOption]) -> ApplyOption | None:
    """Best option for a profile answer; None when nothing fits or two options tie."""
    if DECLINE.search(answer.lower()):
        declining = [o for o in options if DECLINE.search(o.label.lower())]
        return declining[0] if declining else None
    scored = sorted(((_score(answer, o.label), o) for o in options), key=lambda s: -s[0])
    if not scored or scored[0][0] == 0.0 or (len(scored) > 1 and scored[0][0] == scored[1][0]):
        return None
    return scored[0][1]


def _match_options(answer: str, question: ApplyQuestion) -> str | list[str] | None:
    multi = question.kind == "multiselect"
    whole = match_option(answer, question.options)
    if whole is not None:
        return [whole.value] if multi else whole.value
    if not multi:
        return None
    matches = [match_option(part, question.options) for part in re.split(r"[;,\n]", answer) if part.strip()]
    if not matches or any(m is None for m in matches):
        return None
    return list(dict.fromkeys(m.value for m in matches if m))


def _blank(question: ApplyQuestion, note: str) -> ApplyAnswer:
    return ApplyAnswer(value=[] if question.kind == "multiselect" else "", confidence="low", note=note)


def _eeo_answer(question: ApplyQuestion, profile_answer: str) -> ApplyAnswer:
    if not profile_answer.strip():
        return _blank(question, NEEDS_PROFILE)
    if question.kind in ("select", "multiselect"):
        matched = _match_options(profile_answer, question)
        return ApplyAnswer(value=matched) if matched else _blank(question, NO_MATCHING_OPTION)
    return ApplyAnswer(value=profile_answer.strip())


def _first_rule(rules: list[tuple[re.Pattern[str], ContactGetter]], label: str) -> ContactGetter | None:
    return next((getter for pattern, getter in rules if pattern.search(label.lower())), None)


def _deterministic(question: ApplyQuestion, profile: ApplicantProfile) -> ApplyAnswer | None:
    if question.kind == "file":
        return ApplyAnswer(note="Attach your file")
    if LEGAL.search(question.label.lower()):
        return _blank(question, TICK_YOURSELF).model_copy(update={"needs_you": True})
    if eeo := _first_rule(EEO_RULES, question.label):
        return _eeo_answer(question, eeo(profile))
    if question.group in ("demographic", "compliance"):
        return _blank(question, "Voluntary question; answer it yourself")
    getter = _first_rule(CONTACT_RULES, question.label) if question.kind == "text" else None
    if getter is None and question.group == "location" and question.kind == "text":
        getter = _location
    if getter is None:
        return None
    value = getter(profile).strip()
    return ApplyAnswer(value=value) if value else _blank(question, NEEDS_PROFILE)


def fill_deterministic(
    questions: list[ApplyQuestion], profile: ApplicantProfile
) -> tuple[dict[str, ApplyAnswer], list[ApplyQuestion]]:
    """Answers settled in code, and the questions left for the AI."""
    answers: dict[str, ApplyAnswer] = {}
    remaining = []
    for question in questions:
        answer = _deterministic(question, profile)
        if answer is None:
            remaining.append(question)
        else:
            answers[question.key] = answer
    return answers, remaining


def _is_blank(value: str | list[str]) -> bool:
    return not (value.strip() if isinstance(value, str) else value)


def _checked_values(question: ApplyQuestion, item: dict[str, Any]) -> str | list[str] | None:
    """The option values the model chose, or None when any of them is not an option."""
    by_value = {o.value: o.value for o in question.options}
    by_label = {o.label.strip().lower(): o.value for o in question.options}

    def resolve(raw: Any) -> str | None:
        text = str(raw).strip()
        return by_value.get(text) or by_label.get(text.lower())

    if question.kind == "multiselect":
        raw = item.get("values")
        raw = raw if isinstance(raw, list) else ([item["value"]] if item.get("value") else [])
        chosen = [resolve(r) for r in raw]
        return None if any(c is None for c in chosen) else list(dict.fromkeys(c for c in chosen if c))
    text = str(item.get("value") or "").strip()
    if not text:
        return ""
    return resolve(text)


def validate_ai_answers(questions: list[ApplyQuestion], reply: Any) -> dict[str, ApplyAnswer]:
    items = reply.get("answers") if isinstance(reply, dict) else None
    by_key = (
        {i["key"]: i for i in items if isinstance(i, dict) and "key" in i} if isinstance(items, list) else {}
    )
    answers: dict[str, ApplyAnswer] = {}
    for question in questions:
        item = by_key.get(question.key)
        if item is None:
            answers[question.key] = _blank(question, "The model did not answer this one")
            continue
        note = str(item.get("note") or "").strip()
        confidence = "high" if item.get("confidence") == "high" else "low"
        if question.kind in ("select", "multiselect"):
            value = _checked_values(question, item)
            if value is None:
                answers[question.key] = _blank(question, "The model's answer was not one of the options")
                continue
        else:
            value = str(item.get("value") or "").strip()
        answers[question.key] = ApplyAnswer(value=value, confidence=confidence, note=note)
    flag_required_blanks(questions, answers)
    return answers


def without_provider(questions: list[ApplyQuestion]) -> dict[str, ApplyAnswer]:
    return {q.key: _blank(q, NEEDS_PROVIDER) for q in questions}


def flag_required_blanks(questions: list[ApplyQuestion], answers: dict[str, ApplyAnswer]) -> None:
    for question in questions:
        answer = answers.get(question.key)
        if answer and question.required and question.kind != "file" and _is_blank(answer.value):
            answer.confidence = "low"
            answer.note = answer.note or REQUIRED_BLANK
