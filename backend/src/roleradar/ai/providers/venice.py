from typing import Any

from roleradar.ai.providers.openai_compat import OpenAICompatProvider


class VeniceProvider(OpenAICompatProvider):
    default_base_url = "https://api.venice.ai/api/v1"
    native_web_search = True

    def _extra_body(self, web_search: bool) -> dict[str, Any]:
        return {"venice_parameters": {"enable_web_search": "on" if web_search else "off"}}
