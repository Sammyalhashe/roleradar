from collections.abc import Callable
from typing import Any

import httpx

from roleradar.ai.providers.base import AgentResult, CreditStatus, Tool
from roleradar.ai.providers.common import (
    BaseProvider,
    Message,
    ProviderError,
    ProviderFatalError,
    ProviderHTTPError,
    call_tool,
    check_response,
    failed_test,
    get_status,
    post_json,
)
from roleradar.schemas import ConnectionTestResult

_UNSUPPORTED_FORMAT_STATUSES = {400, 404, 415, 422, 500, 501}


class OpenAICompatProvider(BaseProvider):
    """Chat Completions client shared by local servers, OpenRouter, Venice and the OpenAI chat fallback."""

    default_json_mode = "json_object"
    native_web_search = False

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        return headers

    def _model(self, web_search: bool) -> str:
        return self.config.model

    def _extra_body(self, web_search: bool) -> dict[str, Any]:
        return {}

    def _response_format(self, schema: dict[str, Any]) -> dict[str, Any] | None:
        mode = self.config.extra.get("json_mode", self.default_json_mode)
        if mode == "json_schema":
            return {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}}
        if mode == "json_object":
            return {"type": "json_object"}
        return None

    async def _chat(
        self, client: httpx.AsyncClient, messages: list[Message], web_search: bool, **fields: Any
    ) -> dict[str, Any]:
        payload = {
            "model": self._model(web_search),
            "messages": messages,
            **self._extra_body(web_search),
            **fields,
        }
        data = await post_json(
            client, f"{self.base_url}/chat/completions", payload, self._headers(), self.provider_label
        )
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        self.record_usage(
            usage.get("prompt_tokens"), usage.get("completion_tokens"), web_search and self.native_web_search
        )
        return data

    async def _complete_text(
        self, system: str, messages: list[Message], json_schema: dict[str, Any], web_search: bool
    ) -> str:
        chat_messages = [{"role": "system", "content": system}, *messages]
        response_format = self._response_format(json_schema)
        async with self._client() as client:
            try:
                fields = {"response_format": response_format} if response_format else {}
                data = await self._chat(client, chat_messages, web_search, **fields)
            except ProviderHTTPError as e:
                if response_format is None or e.status not in _UNSUPPORTED_FORMAT_STATUSES:
                    raise
                data = await self._chat(client, chat_messages, web_search)
        return _first_message(data).get("content") or ""

    async def _agent_loop(self, system: str, user: str, tools: list[Tool], max_steps: int) -> AgentResult:
        messages: list[Message] = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        specs = [
            {
                "type": "function",
                "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
            }
            for t in tools
        ]
        by_name = {t.name: t for t in tools}
        record: list[dict[str, Any]] = []
        citations: list[str] = []
        async with self._client() as client:
            for step in range(max_steps):
                fields: dict[str, Any] = {"tools": specs} if specs else {}
                if specs and step == max_steps - 1:
                    fields["tool_choice"] = "none"
                message = _first_message(await self._chat(client, messages, self.config.web_search, **fields))
                citations += _citations(message)
                calls = message.get("tool_calls") or []
                if not calls:
                    return AgentResult(
                        text=message.get("content") or "", tool_calls=record, citations=citations
                    )
                messages.append({"role": "assistant", "content": message.get("content"), "tool_calls": calls})
                for call in calls:
                    fn = call.get("function", {})
                    result = await call_tool(by_name, fn.get("name", ""), fn.get("arguments"), record)
                    messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": result})
        raise ProviderError(f"agent did not produce a final answer within {max_steps} steps")

    async def _balance_or_probe(self, path: str, read_balance: Callable[[Any], float | None]) -> CreditStatus:
        """Ask the provider's balance endpoint; any answer we cannot read defers to the connection probe."""
        try:
            async with self._client() as client:
                body = check_response(
                    await client.get(f"{self.base_url}{path}", headers=self._headers()), self.provider_label
                )
        except ProviderFatalError as e:
            return CreditStatus(ok=False, balance_usd=None, detail=str(e))
        except (httpx.HTTPError, ProviderError):
            return await super().check_credits()
        balance = read_balance(body)
        if balance is None:
            return await super().check_credits()
        return CreditStatus(
            ok=True, balance_usd=balance, detail=f"{self.provider_label} balance ${balance:.2f}"
        )

    async def test_connection(self) -> ConnectionTestResult:
        try:
            async with self._client() as client:
                status, body = await get_status(client, f"{self.base_url}/models", self._headers())
        except httpx.HTTPError as e:
            return failed_test(e)
        if status >= 400:
            return ConnectionTestResult(ok=False, message=f"HTTP {status}: {str(body)[:200]}")
        ids = [m.get("id") for m in body.get("data", [])] if isinstance(body, dict) else []
        if self.config.model not in ids:
            return ConnectionTestResult(
                ok=False,
                message=f"Connected, but model '{self.config.model}' is not among {len(ids)} served models",
                model_available=False,
            )
        return ConnectionTestResult(
            ok=True, message=f"Connected; model '{self.config.model}' is available", model_available=True
        )


def number_at(body: Any, *path: str) -> float | None:
    """A real number found by walking dicts along `path`; strings and booleans do not count."""
    for key in path:
        body = body.get(key) if isinstance(body, dict) else None
    return float(body) if isinstance(body, int | float) and not isinstance(body, bool) else None


def _first_message(data: dict[str, Any]) -> dict[str, Any]:
    choices = data.get("choices") or []
    if not choices:
        raise ProviderError(f"response had no choices: {str(data)[:200]}")
    return choices[0].get("message") or {}


def _citations(message: dict[str, Any]) -> list[str]:
    urls = []
    for note in message.get("annotations") or []:
        url = (note.get("url_citation") or {}).get("url") or note.get("url")
        if url:
            urls.append(url)
    return urls
