import re

from roleradar.schemas import AppSettingsOut

ENGINEERING_TITLE = re.compile(
    r"engineer|developer|\bdev\b|\bsre\b|reliability|infrastructure|\binfra\b|architect|programmer|"
    r"\bquant|devops|\bsystems?\b|compiler|technical staff|\bmts\b|researcher|research scientist|"
    r"software|firmware|kernel|low[- ]latency|\bhacker\b",
    re.I,
)


def apply_prefilter(title: str, description: str, settings: AppSettingsOut) -> tuple[bool, str | None]:
    if not settings.prefilter_enabled:
        return True, None
    for pattern in settings.prefilter_exclude_title_patterns:
        if re.search(pattern, title, re.I):
            return False, f"title matches excluded pattern {pattern}"
    if settings.prefilter_require_engineering and not ENGINEERING_TITLE.search(title):
        return False, "title does not look like an engineering role"
    return True, None
