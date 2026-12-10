import asyncio
import json
from abc import abstractmethod
from typing import Any

import httpx

from roleradar.ai.jsonutil import extract_json, schema_errors
from roleradar.ai.providers.base import AgentResult, LLMProvider, ProviderConfig, Tool
from roleradar.schemas import ConnectionTestResult

Message = dict[str, Any]

REPAIR_PROMPT = (
    "Your previous reply was not valid JSON for the required schema ({problem}). "
    "Reply again with ONLY the corrected JSON object: no prose, no code fences."
)


class ProviderError(Exception):
    pass


class ProviderHTTPError(ProviderError):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:500]}")
        self.status = status


def check_response(resp: httpx.Response) -> dict[str, Any]:
    if resp.status_code >= 400:
        raise ProviderHTTPError(resp.status_code, resp.text)
    try:
        return resp.json()
    except ValueError as e:
        raise ProviderError(f"non-JSON response: {resp.text[:200]}") from e


def json_instructions(schema: dict[str, Any]) -> str:
    return (
        "Respond with a single JSON object (no prose, no code fences) matching this JSON schema:\n"
        + json.dumps(schema)
    )


def parse_checked(text: str, schema: dict[str, Any]) -> dict[str, Any]:
    value = extract_json(text)
    errors = schema_errors(value, schema)
    if errors:
        raise ValueError("; ".join(errors[:5]))
    return value


async def call_tool(tools: dict[str, Tool], name: str, arguments: Any, record: list[dict[str, Any]]) -> str:
    """Run a model-requested tool; failures are returned to the model as text rather than raised."""
    args: dict[str, Any] = {}
    try:
        args = json.loads(arguments or "{}") if isinstance(arguments, str) else dict(arguments or {})
        tool = tools.get(name)
        result = await tool.handler(**args) if tool else f"error: unknown tool '{name}'"
    except Exception as e:  # noqa: BLE001 - the model gets the error and can adapt
        result = f"error: {type(e).__name__}: {e}"
    record.append({"name": name, "arguments": args, "result": result[:500]})
    return result


class BaseProvider(LLMProvider):
    default_base_url: str | None = None

    def __init__(self, config: ProviderConfig):
        super().__init__(config)
        self._semaphore = asyncio.Semaphore(max(1, config.concurrency))

    @property
    def base_url(self) -> str:
        url = self.config.base_url or self.default_base_url
        if not url:
            raise ProviderError("a base URL is required for this provider")
        return url.rstrip("/")

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self.config.timeout_s)

    async def complete_json(self, system: str, user: str, json_schema: dict[str, Any]) -> dict[str, Any]:
        system = f"{system}\n\n{json_instructions(json_schema)}"
        messages: list[Message] = [{"role": "user", "content": user}]
        async with self._semaphore:
            text = await self._complete_text(system, messages, json_schema)
            try:
                return parse_checked(text, json_schema)
            except ValueError as e:
                problem = str(e)
            messages += [
                {"role": "assistant", "content": text or "(empty)"},
                {"role": "user", "content": REPAIR_PROMPT.format(problem=problem)},
            ]
            text = await self._complete_text(system, messages, json_schema)
        try:
            return parse_checked(text, json_schema)
        except ValueError as e:
            raise ProviderError(f"model returned invalid JSON even after a repair attempt: {e}") from e

    async def run_agent(self, system: str, user: str, tools: list[Tool], max_steps: int = 8) -> AgentResult:
        async with self._semaphore:
            return await self._agent_loop(system, user, tools, max(1, max_steps))

    @abstractmethod
    async def test_connection(self) -> ConnectionTestResult: ...

    @abstractmethod
    async def _complete_text(self, system: str, messages: list[Message], json_schema: dict[str, Any]) -> str:
        """One round-trip returning the raw model text (ideally JSON)."""

    @abstractmethod
    async def _agent_loop(self, system: str, user: str, tools: list[Tool], max_steps: int) -> AgentResult: ...


async def get_status(client: httpx.AsyncClient, url: str, headers: dict[str, str]) -> tuple[int, Any]:
    resp = await client.get(url, headers=headers)
    try:
        body = resp.json()
    except ValueError:
        body = resp.text
    return resp.status_code, body


def failed_test(e: Exception) -> ConnectionTestResult:
    return ConnectionTestResult(ok=False, message=f"{type(e).__name__}: {e}")
