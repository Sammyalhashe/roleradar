from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from roleradar.schemas import ConnectionTestResult


@dataclass
class ProviderConfig:
    type: str
    model: str
    base_url: str | None = None
    api_key: str | None = None
    web_search: bool = False
    timeout_s: int = 120
    concurrency: int = 4
    account_dir: str | None = None
    owner_is_admin: bool = True
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class CreditStatus:
    ok: bool
    balance_usd: float | None
    detail: str


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., Awaitable[str]]


@dataclass
class AgentResult:
    text: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)


class LLMProvider(ABC):
    def __init__(self, config: ProviderConfig):
        self.config = config
        self.usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "web_search_calls": 0}

    def record_usage(self, input_tokens: Any = 0, output_tokens: Any = 0, web_search: bool = False) -> None:
        """Add one request to the running totals; providers may report malformed counts, which count as 0."""
        self.usage["calls"] += 1
        self.usage["input_tokens"] += input_tokens if isinstance(input_tokens, int) else 0
        self.usage["output_tokens"] += output_tokens if isinstance(output_tokens, int) else 0
        self.usage["web_search_calls"] += web_search

    @abstractmethod
    async def test_connection(self) -> ConnectionTestResult: ...

    async def check_credits(self) -> CreditStatus:
        """Without a balance endpoint, a bad key or no credit shows up as a failed connection test."""
        result = await self.test_connection()
        return CreditStatus(ok=result.ok, balance_usd=None, detail=result.message)

    @abstractmethod
    async def complete_json(
        self, system: str, user: str, json_schema: dict[str, Any], web_search: bool = False
    ) -> dict[str, Any]:
        """Return a parsed JSON object conforming (best effort) to json_schema.

        Searches only when both the provider's web_search flag and this argument are true."""

    @abstractmethod
    async def run_agent(self, system: str, user: str, tools: list[Tool], max_steps: int = 8) -> AgentResult:
        """Run a tool-calling loop (plus native web search when enabled) and return the final text."""
