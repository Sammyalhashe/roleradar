from roleradar.ai.providers.openai_compat import OpenAICompatProvider


class LocalProvider(OpenAICompatProvider):
    """Ollama / vLLM / llama.cpp / LM Studio; no native web search, so search only via backend tools."""

    default_base_url = "http://localhost:11434/v1"
