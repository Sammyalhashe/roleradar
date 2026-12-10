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
    extra: dict[str, Any] = field(default_factory=dict)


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

    @abstractmethod
    async def test_connection(self) -> ConnectionTestResult: ...

    @abstractmethod
    async def complete_json(self, system: str, user: str, json_schema: dict[str, Any]) -> dict[str, Any]:
        """Return a parsed JSON object conforming (best effort) to json_schema."""

    @abstractmethod
    async def run_agent(self, system: str, user: str, tools: list[Tool], max_steps: int = 8) -> AgentResult:
        """Run a tool-calling loop (plus native web search when enabled) and return the final text."""
