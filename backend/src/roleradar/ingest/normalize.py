import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from roleradar.models import WorkMode
from roleradar.scrapers.base import RawPosting

TRACKING_PARAMS = {"gh_src", "lever-source", "lever-origin", "ref", "src", "source"}
REQ_ID = re.compile(r"[\(\[]\s*(?:req(?:uisition)?\s*(?:id|#)?\s*:?\s*)?[A-Za-z]{0,3}-?\d{3,}\s*[\)\]]", re.I)
TRAILING_REQ_ID = re.compile(r"\s[-–|]\s*(?:req\w*\s*(?:id|#)?\s*:?\s*)?[A-Z]{1,3}-?\d{3,}$", re.I)

TECH_VOCAB: dict[str, str] = {
    "C++": r"c\+\+(?!\s?(?:17|20|23))",
    "C++17": r"c\+\+\s?17",
    "C++20": r"c\+\+\s?20",
    "C++23": r"c\+\+\s?23",
    "Rust": r"\brust\b",
    "Python": r"\bpython\b",
    "Cython": r"\bcython\b",
    "Java": r"\bjava\b",
    "Kotlin": r"\bkotlin\b",
    "TypeScript": r"\btypescript\b",
    "OCaml": r"\bocaml\b",
    "Haskell": r"\bhaskell\b",
    "Kafka": r"\bkafka\b",
    "RDMA": r"\brdma\b",
    "DPDK": r"\bdpdk\b",
    "FPGA": r"\bfpga\b",
    "Linux kernel": r"linux kernel|kernel bypass|\beBPF\b",
    "LLVM": r"\bllvm\b",
    "MLIR": r"\bmlir\b",
    "GCC": r"\bgcc\b",
    "CUDA": r"\bcuda\b",
    "Kubernetes": r"\bkubernetes\b|\bk8s\b",
    "Docker": r"\bdocker\b",
    "Solana": r"\bsolana\b",
    "EVM": r"\bevm\b",
    "Solidity": r"\bsolidity\b",
    "Spark": r"\bapache spark\b|\bspark\b",
    "PostgreSQL": r"\bpostgres(?:ql)?\b",
    "ClickHouse": r"\bclickhouse\b",
    "PyTorch": r"\bpytorch\b",
    "gRPC": r"\bgrpc\b",
    "Low latency": r"low[- ]latency",
}
_TECH_PATTERNS = {name: re.compile(p, re.I) for name, p in TECH_VOCAB.items()}
_GO_CASE_SENSITIVE = re.compile(
    r"(?<![A-Za-z])Go(?=\s*(?:,|/|\)|programming|\band\b|\bor\b))|(?<=[,/(])\s*Go\b"
)
_GOLANG = re.compile(r"\bgolang\b", re.I)

_AMOUNT = r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s?([kK])?"
_CURRENCY = r"(?:\$|USD\s?|US\$)"
_RANGE_SEP = rf"(?:\s*(?:-|–|—|to|and)\s*|\s+(?={_CURRENCY}))"
SALARY_RANGE = re.compile(
    rf"{_CURRENCY}\s?{_AMOUNT}{_RANGE_SEP}(?:{_CURRENCY}\s?)?{_AMOUNT}(?P<tail>.{{0,25}})", re.I | re.S
)
SALARY_RANGE_USD_SUFFIX = re.compile(
    rf"{_AMOUNT}\s*(?:-|–|—|to|and)\s*{_AMOUNT}\s*USD(?P<tail>.{{0,25}})", re.I | re.S
)
SALARY_SINGLE = re.compile(
    rf"(?:salary|base pay|compensation)[^$.\n]{{0,60}}{_CURRENCY}\s?{_AMOUNT}(?P<tail>.{{0,25}})", re.I | re.S
)
MIN_SINGLE_SALARY = 30_000
HOURLY = re.compile(r"/\s?h(?:ou)?r|per hour|hourly|an hour", re.I)


@dataclass
class NormalizedJob:
    source: str
    company_name: str
    external_id: str | None
    canonical_url: str
    title: str
    normalized_title: str
    location: str
    work_mode: str
    salary_text: str | None
    salary_min: int | None
    salary_max: int | None
    tech_keywords: list[str]
    description: str
    posted_at: datetime | None
    content_hash: str
    extra: dict = field(default_factory=dict)


def html_to_text(html: str) -> str:
    html = re.sub(r"<br\s*/?>|</(?:p|div|h[1-6]|ul|ol|tr)>", "\n", html, flags=re.I)
    html = re.sub(r"<li[^>]*>", "\n- ", html, flags=re.I)
    tree = HTMLParser(html)
    tree.strip_tags(["script", "style"])
    text = tree.text(deep=True, separator="")
    lines = (" ".join(line.split()) for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def normalize_title(title: str) -> str:
    cleaned = REQ_ID.sub(" ", title)
    cleaned = TRAILING_REQ_ID.sub("", cleaned)
    return " ".join(re.sub(r"[^a-z0-9+#]+", " ", cleaned.lower()).split())


def canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    ]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), ""))


def detect_work_mode(workplace_type: str | None, location: str, description: str) -> str:
    for text in (workplace_type or "", location):
        lowered = text.lower()
        if "hybrid" in lowered:
            return WorkMode.hybrid
        if "remote" in lowered:
            return WorkMode.remote
        if re.search(r"on-?\s?site|in[- ]office", lowered):
            return WorkMode.onsite
    lowered = description.lower()
    if re.search(r"\bhybrid\b", lowered):
        return WorkMode.hybrid
    if re.search(r"fully remote|100% remote|remote[- ]first|work from anywhere", lowered):
        return WorkMode.remote
    if re.search(r"\bon-?site\b|in[- ]office", lowered):
        return WorkMode.onsite
    return WorkMode.unknown


def _to_dollars(number: str, k_suffix: str | None, force_k: bool) -> int:
    value = float(number.replace(",", ""))
    return int(value * 1000) if (k_suffix or (force_k and value < 1000)) else int(value)


def parse_salary(text: str) -> tuple[str | None, int | None, int | None]:
    """First annual USD range in text, else a stated base salary; hourly and tiny figures are ignored."""
    for pattern in (SALARY_RANGE, SALARY_RANGE_USD_SUFFIX):
        for match in pattern.finditer(text):
            low_n, low_k, high_n, high_k = match.group(1, 2, 3, 4)
            if HOURLY.search(match.group("tail")):
                continue
            shared_k = bool(high_k)
            low = _to_dollars(low_n, low_k, shared_k)
            high = _to_dollars(high_n, high_k, False)
            if low < 1000 or high < 1000 or low > high:
                continue
            return _matched_text(match), low, high
    for match in SALARY_SINGLE.finditer(text):
        amount_n, amount_k = match.group(1, 2)
        amount = _to_dollars(amount_n, amount_k, False)
        if HOURLY.search(match.group("tail")) or amount < MIN_SINGLE_SALARY:
            continue
        return _matched_text(match), amount, amount
    return None, None, None


def _matched_text(match: re.Match) -> str:
    return match.group(0)[: match.end("tail") - len(match.group("tail"))].strip()


def detect_tech(text: str) -> list[str]:
    found = [name for name, pattern in _TECH_PATTERNS.items() if pattern.search(text)]
    if _GOLANG.search(text) or _GO_CASE_SENSITIVE.search(text):
        found.append("Go")
    return found


def content_hash(title: str, location: str, salary_text: str | None, description: str) -> str:
    payload = "\x1f".join([title, location, salary_text or "", description])
    return hashlib.sha256(payload.encode()).hexdigest()


def normalize(raw: RawPosting) -> NormalizedJob:
    description = html_to_text(raw.description) if raw.description_is_html else raw.description.strip()
    title = " ".join(raw.title.split())
    location = " ".join(raw.location.split())

    salary_text, salary_min, salary_max = raw.salary_text, raw.salary_min, raw.salary_max
    if salary_min is None and salary_max is None:
        parsed = parse_salary(raw.salary_text) if raw.salary_text else (None, None, None)
        if parsed[1] is None:
            parsed = parse_salary(description)
        parsed_text, salary_min, salary_max = parsed
        salary_text = raw.salary_text or parsed_text

    return NormalizedJob(
        source=raw.source,
        company_name=raw.company_name,
        external_id=raw.external_id,
        canonical_url=canonical_url(raw.url),
        title=title,
        normalized_title=normalize_title(title),
        location=location,
        work_mode=detect_work_mode(raw.workplace_type, location, description),
        salary_text=salary_text,
        salary_min=salary_min,
        salary_max=salary_max,
        tech_keywords=detect_tech(f"{title}\n{description}"),
        description=description,
        posted_at=raw.posted_at,
        content_hash=content_hash(title, location, salary_text, description),
    )
