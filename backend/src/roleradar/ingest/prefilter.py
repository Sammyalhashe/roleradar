import re
from typing import Protocol

from roleradar.models import WorkMode
from roleradar.schemas import AppSettingsOut

ENGINEERING_TITLE = re.compile(
    r"engineer|developer|\bdev\b|\bsre\b|reliability|infrastructure|\binfra\b|architect|programmer|"
    r"\bquant|devops|\bsystems?\b|compiler|technical staff|\bmts\b|researcher|research scientist|"
    r"software|firmware|kernel|low[- ]latency|\bhacker\b",
    re.I,
)


class Prefilterable(Protocol):
    title: str
    location: str
    work_mode: str


def _outside_target_locations(job: Prefilterable, targets: list[str]) -> bool:
    if not targets or job.work_mode == WorkMode.remote or not job.location:
        return False
    location = job.location.lower()
    return not any(target.lower() in location for target in targets)


def apply_prefilter(job: Prefilterable, settings: AppSettingsOut) -> tuple[bool, str | None]:
    if not settings.prefilter_enabled:
        return True, None
    for pattern in settings.prefilter_exclude_title_patterns:
        if re.search(pattern, job.title, re.I):
            return False, f"title matches excluded pattern {pattern}"
    if settings.prefilter_require_engineering and not ENGINEERING_TITLE.search(job.title):
        return False, "title does not look like an engineering role"
    if _outside_target_locations(job, settings.prefilter_target_locations):
        return False, f'location "{job.location}" is outside target locations'
    return True, None
