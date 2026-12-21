from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ROLERADAR_", env_file=".env", extra="ignore")

    data_dir: Path = Path("./data")
    secret_key: str | None = None
    cli_providers: str = ""
    claude_bin: str | None = None
    codex_bin: str | None = None
    cli_sandbox: Literal["bwrap", "none"] = "none"
    cli_max_concurrent: int = 3
    allowed_hosts: str = "*"
    # When set, /mcp requires "Authorization: Bearer <token>".
    mcp_token: str | None = None
    # Cloudflare Access: a team name ("salh") or an issuer URL, plus the app's AUD tag. Unset means
    # single-user mode, where every request is the owner.
    access_team_domain: str | None = None
    access_aud: str | None = None
    admin_emails: str = ""
    # host:port pairs resume URLs may fetch even though they resolve to private addresses
    fetch_allowed_hosts: str = ""
    sync_interval_minutes: int = 0
    log_level: str = "INFO"
    api_base_for_scheduler: str = "http://127.0.0.1:8420"
    skip_seed_verification: bool = False
    seed_watchlist: bool = True
    default_standing_context: str = (
        "Senior software engineer. Describe your current compensation, target locations and work modes, "
        "and core strengths here; the ranker uses it to judge fit and pay."
    )
    default_comp_baseline: int = 200_000
    # Apple rejects localhost subjects; py_vapid accepts mailto: or an https URL with no path.
    vapid_subject: str = "https://github.com"
    fcm_credentials_file: str | None = None

    greenhouse_base: str = "https://boards-api.greenhouse.io"
    ashby_base: str = "https://api.ashbyhq.com"
    ashby_jobs_base: str = "https://jobs.ashbyhq.com"
    lever_base: str = "https://api.lever.co"
    hn_algolia_base: str = "https://hn.algolia.com"
    builtin_base: str = "https://builtin.com"
    leetcode_liquidslr_base: str = (
        "https://raw.githubusercontent.com/liquidslr/leetcode-company-wise-problems/main"
    )
    leetcode_snehasishroy_base: str = (
        "https://raw.githubusercontent.com/snehasishroy/leetcode-companywise-interview-questions/master"
    )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "roleradar.db"

    @property
    def resume_dir(self) -> Path:
        return self.data_dir / "resumes"

    @property
    def allowed_host_list(self) -> list[str]:
        return [h.strip() for h in self.allowed_hosts.split(",") if h.strip()] or ["*"]

    @property
    def fetch_allowed_host_ports(self) -> set[tuple[str, int]]:
        pairs = set()
        for entry in self.fetch_allowed_hosts.split(","):
            host, _, port = entry.strip().rpartition(":")
            if host and port.isdigit():
                pairs.add((host.lower(), int(port)))
        return pairs

    @property
    def access_enabled(self) -> bool:
        return bool(self.access_team_domain and self.access_aud)

    @property
    def access_issuer(self) -> str:
        domain = (self.access_team_domain or "").strip().rstrip("/")
        if domain.startswith(("https://", "http://")):
            return domain
        return f"https://{domain if '.' in domain else f'{domain}.cloudflareaccess.com'}"

    @property
    def admin_email_list(self) -> list[str]:
        return [e.strip().lower() for e in self.admin_emails.split(",") if e.strip()]

    @property
    def enabled_cli_providers(self) -> set[str]:
        return {p.strip() for p in self.cli_providers.split(",") if p.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
