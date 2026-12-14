from typing import Any

import httpx

from roleradar.ai.providers.base import AgentResult, Tool
from roleradar.ai.providers.common import (
    Message,
    ProviderError,
    ProviderHTTPError,
    call_tool,
    failed_test,
    get_status,
    post_json,
)
from roleradar.ai.providers.openai_compat import OpenAICompatProvider
from roleradar.schemas import ConnectionTestResult


class OpenAIProvider(OpenAICompatProvider):
    """Responses API by default (native web_search tool); `extra.api_mode = "chat"` uses Chat Completions."""

    default_base_url = "https://api.openai.com/v1"
    default_json_mode = "json_schema"

    @property
    def _use_chat(self) -> bool:
        return self.config.extra.get("api_mode", "responses") == "chat"

    async def _respond(self, client: httpx.AsyncClient, payload: dict[str, Any]) -> dict[str, Any]:
        data = await post_json(
            client,
            f"{self.base_url}/responses",
            {"model": self.config.model, **payload},
            self._headers(),
            self.provider_label,
        )
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        searched = any(t.get("type") == "web_search" for t in payload.get("tools") or [])
        self.record_usage(usage.get("input_tokens"), usage.get("output_tokens"), searched)
        return data

    async def _complete_text(
        self, system: str, messages: list[Message], json_schema: dict[str, Any], web_search: bool
    ) -> str:
        if self._use_chat:
            return await super()._complete_text(system, messages, json_schema, web_search)
        payload: dict[str, Any] = {"instructions": system, "input": messages}
        text_format = {
            "format": {"type": "json_schema", "name": "result", "schema": json_schema, "strict": False}
        }
        async with self._client() as client:
            try:
                data = await self._respond(client, {**payload, "text": text_format})
            except ProviderHTTPError as e:
                if e.status != 400:
                    raise
                data = await self._respond(client, payload)
        return _output_text(data)

    async def _agent_loop(self, system: str, user: str, tools: list[Tool], max_steps: int) -> AgentResult:
        if self._use_chat:
            return await super()._agent_loop(system, user, tools, max_steps)
        specs: list[dict[str, Any]] = [{"type": "web_search"}] if self.config.web_search else []
        specs += [
            {"type": "function", "name": t.name, "description": t.description, "parameters": t.parameters}
            for t in tools
        ]
        by_name = {t.name: t for t in tools}
        items: list[dict[str, Any]] = [{"role": "user", "content": user}]
        record: list[dict[str, Any]] = []
        async with self._client() as client:
            for step in range(max_steps):
                payload: dict[str, Any] = {"instructions": system, "input": items}
                if specs:
                    payload["tools"] = specs
                    if step == max_steps - 1:
                        payload["tool_choice"] = "none"
                data = await self._respond(client, payload)
                output = data.get("output") or []
                calls = [o for o in output if o.get("type") == "function_call"]
                if not calls:
                    return AgentResult(
                        text=_output_text(data), tool_calls=record, citations=_citations(output)
                    )
                items += output
                for call in calls:
                    result = await call_tool(by_name, call.get("name", ""), call.get("arguments"), record)
                    items.append(
                        {"type": "function_call_output", "call_id": call.get("call_id"), "output": result}
                    )
        raise ProviderError(f"agent did not produce a final answer within {max_steps} steps")

    async def test_connection(self) -> ConnectionTestResult:
        try:
            async with self._client() as client:
                status, body = await get_status(
                    client, f"{self.base_url}/models/{self.config.model}", self._headers()
                )
        except httpx.HTTPError as e:
            return failed_test(e)
        if status == 404:
            return ConnectionTestResult(
                ok=False, message=f"Model '{self.config.model}' not found for this key", model_available=False
            )
        if status >= 400:
            return ConnectionTestResult(ok=False, message=f"HTTP {status}: {str(body)[:200]}")
        return ConnectionTestResult(
            ok=True, message=f"Connected; model '{self.config.model}' is available", model_available=True
        )


def _output_text(data: dict[str, Any]) -> str:
    parts = [
        content.get("text", "")
        for item in data.get("output") or []
        if item.get("type") == "message"
        for content in item.get("content") or []
        if content.get("type") == "output_text"
    ]
    return "".join(parts)


def _citations(output: list[dict[str, Any]]) -> list[str]:
    return [
        note["url"]
        for item in output
        if item.get("type") == "message"
        for content in item.get("content") or []
        for note in content.get("annotations") or []
        if note.get("type") == "url_citation" and note.get("url")
    ]
