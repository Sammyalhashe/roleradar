import json
from typing import Any

import httpx

from roleradar.ai.providers.base import AgentResult, Tool
from roleradar.ai.providers.common import (
    BaseProvider,
    Message,
    ProviderError,
    call_tool,
    failed_test,
    get_status,
    post_json,
)
from roleradar.schemas import ConnectionTestResult

ANTHROPIC_VERSION = "2023-06-01"
JSON_TOOL_NAME = "emit_json"
WEB_SEARCH_TOOL = {"type": "web_search_20250305", "name": "web_search", "max_uses": 5}


class AnthropicProvider(BaseProvider):
    default_base_url = "https://api.anthropic.com/v1"

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self.config.api_key or "",
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }

    async def _messages(self, client: httpx.AsyncClient, payload: dict[str, Any]) -> dict[str, Any]:
        body = {
            "model": self.config.model,
            "max_tokens": int(self.config.extra.get("max_tokens", 4096)),
            **payload,
        }
        data = await post_json(
            client, f"{self.base_url}/messages", body, self._headers(), self.provider_label
        )
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        searched = any(str(t.get("type", "")).startswith("web_search") for t in payload.get("tools") or [])
        self.record_usage(usage.get("input_tokens"), usage.get("output_tokens"), searched)
        return data

    async def _complete_text(
        self, system: str, messages: list[Message], json_schema: dict[str, Any], web_search: bool
    ) -> str:
        payload = {
            "system": system,
            "messages": messages,
            "tools": [
                {
                    "name": JSON_TOOL_NAME,
                    "description": "Return the final answer as JSON.",
                    "input_schema": json_schema,
                }
            ],
            "tool_choice": {"type": "tool", "name": JSON_TOOL_NAME},
        }
        async with self._client() as client:
            data = await self._messages(client, payload)
        for block in data.get("content") or []:
            if block.get("type") == "tool_use" and block.get("name") == JSON_TOOL_NAME:
                return json.dumps(block.get("input"))
        return _text(data.get("content") or [])

    async def _agent_loop(self, system: str, user: str, tools: list[Tool], max_steps: int) -> AgentResult:
        specs: list[dict[str, Any]] = [dict(WEB_SEARCH_TOOL)] if self.config.web_search else []
        specs += [{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools]
        by_name = {t.name: t for t in tools}
        messages: list[Message] = [{"role": "user", "content": user}]
        record: list[dict[str, Any]] = []
        citations: list[str] = []
        async with self._client() as client:
            for step in range(max_steps):
                payload: dict[str, Any] = {"system": system, "messages": messages}
                if specs:
                    payload["tools"] = specs
                    if step == max_steps - 1:
                        payload["tool_choice"] = {"type": "none"}
                data = await self._messages(client, payload)
                content = data.get("content") or []
                citations += _citations(content)
                stop = data.get("stop_reason")
                if stop not in ("tool_use", "pause_turn"):
                    return AgentResult(text=_text(content), tool_calls=record, citations=citations)
                messages.append({"role": "assistant", "content": content})
                if stop == "tool_use":
                    results = [
                        {
                            "type": "tool_result",
                            "tool_use_id": block["id"],
                            "content": await call_tool(
                                by_name, block.get("name", ""), block.get("input"), record
                            ),
                        }
                        for block in content
                        if block.get("type") == "tool_use"
                    ]
                    messages.append({"role": "user", "content": results})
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
                ok=False, message=f"Model '{self.config.model}' not found", model_available=False
            )
        if status >= 400:
            return ConnectionTestResult(ok=False, message=f"HTTP {status}: {str(body)[:200]}")
        return ConnectionTestResult(
            ok=True, message=f"Connected; model '{self.config.model}' is available", model_available=True
        )


def _text(content: list[dict[str, Any]]) -> str:
    return "".join(block.get("text", "") for block in content if block.get("type") == "text")


def _citations(content: list[dict[str, Any]]) -> list[str]:
    return [
        cite["url"]
        for block in content
        if block.get("type") == "text"
        for cite in block.get("citations") or []
        if cite.get("url")
    ]
