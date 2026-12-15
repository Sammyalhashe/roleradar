import hashlib

from roleradar.coverletter import resume_fingerprint
from roleradar.models import Resume
from roleradar.schemas import ApplicantProfile


def kit_fingerprint(profile: ApplicantProfile, resume: Resume, comp_baseline: int) -> str:
    """Hash of every non-job input to a kit: the applicant profile plus the resume side."""
    payload = f"{profile.model_dump_json()}:{resume_fingerprint(resume, comp_baseline)}"
    return hashlib.sha256(payload.encode()).hexdigest()
