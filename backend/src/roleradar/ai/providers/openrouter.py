from typing import Any

import httpx

from roleradar.ai.providers.base import CreditStatus
from roleradar.ai.providers.common import failed_test, get_status
from roleradar.ai.providers.openai_compat import OpenAICompatProvider, number_at
from roleradar.schemas import ConnectionTestResult

ONLINE_SUFFIX = ":online"


class OpenRouterProvider(OpenAICompatProvider):
    default_base_url = "https://openrouter.ai/api/v1"
    native_web_search = True

    @property
    def _web_mode(self) -> str:
        return self.config.extra.get("web_mode", "suffix")

    def _headers(self) -> dict[str, str]:
        return {
            **super()._headers(),
            "HTTP-Referer": self.config.extra.get("referer", "https://github.com/roleradar/roleradar"),
            "X-Title": "RoleRadar",
        }

    def _model(self, web_search: bool) -> str:
        model = self.config.model
        if web_search and self._web_mode == "suffix" and not model.endswith(ONLINE_SUFFIX):
            return model + ONLINE_SUFFIX
        return model

    def _extra_body(self, web_search: bool) -> dict[str, Any]:
        if web_search and self._web_mode == "plugin":
            return {"plugins": [{"id": "web"}]}
        return {}

    async def check_credits(self) -> CreditStatus:
        def remaining(body: Any) -> float | None:
            credits, usage = (number_at(body, "data", name) for name in ("total_credits", "total_usage"))
            return None if credits is None or usage is None else credits - usage

        return await self._balance_or_probe("/credits", remaining)

    async def test_connection(self) -> ConnectionTestResult:
        """/models is public on OpenRouter, so the key is checked separately via /key."""
        listed = await super().test_connection()
        if not listed.ok:
            return listed
        try:
            async with self._client() as client:
                status, body = await get_status(client, f"{self.base_url}/key", self._headers())
        except httpx.HTTPError as e:
            return failed_test(e)
        if status >= 400:
            return ConnectionTestResult(
                ok=False, message=f"API key rejected (HTTP {status}): {str(body)[:200]}", model_available=True
            )
        return listed
