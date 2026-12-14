import hashlib

from roleradar.models import Resume
from roleradar.ranking import profile_hash


def resume_fingerprint(resume: Resume, comp_baseline: int) -> str:
    """Hash of every resume-side input to a letter: the ranking profile plus the style sample."""
    sample = hashlib.sha256((resume.cover_letter_sample or "").encode()).hexdigest()
    return hashlib.sha256(f"{profile_hash(resume, comp_baseline)}:{sample}".encode()).hexdigest()
