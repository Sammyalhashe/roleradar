from typing import Any

from roleradar.ai.providers.openai_compat import OpenAICompatProvider


class VeniceProvider(OpenAICompatProvider):
    default_base_url = "https://api.venice.ai/api/v1"

    def _extra_body(self) -> dict[str, Any]:
        return {"venice_parameters": {"enable_web_search": "on" if self.config.web_search else "off"}}
