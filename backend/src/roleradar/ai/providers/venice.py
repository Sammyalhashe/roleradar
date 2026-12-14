from typing import Any

from roleradar.ai.providers.base import CreditStatus
from roleradar.ai.providers.openai_compat import OpenAICompatProvider, number_at


class VeniceProvider(OpenAICompatProvider):
    default_base_url = "https://api.venice.ai/api/v1"
    native_web_search = True

    def _extra_body(self, web_search: bool) -> dict[str, Any]:
        return {"venice_parameters": {"enable_web_search": "on" if web_search else "off"}}

    async def check_credits(self) -> CreditStatus:
        # Shape not confirmed against a live response; anything else defers to the probe.
        # DIEM-only balances are ambiguous too, so a zero USD balance with DIEM present also defers.
        def usd_balance(body: Any) -> float | None:
            usd = number_at(body, "data", "balances", "USD")
            diem = number_at(body, "data", "balances", "DIEM")
            return None if usd == 0 and diem else usd

        return await self._balance_or_probe("/api_keys/rate_limits", usd_balance)
