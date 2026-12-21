from roleradar.ai.providers.anthropic import AnthropicProvider
from roleradar.ai.providers.base import AgentResult, LLMProvider, ProviderConfig, Tool
from roleradar.ai.providers.cli import ClaudeCLIProvider, CodexCLIProvider, resolve_binary
from roleradar.ai.providers.common import ProviderError
from roleradar.ai.providers.local import LocalProvider
from roleradar.ai.providers.openai import OpenAIProvider
from roleradar.ai.providers.openrouter import OpenRouterProvider
from roleradar.ai.providers.venice import VeniceProvider
from roleradar.config import Settings
from roleradar.models import ProviderType
from roleradar.schemas import ProviderTypeInfo

PROVIDER_CLASSES: dict[str, type[LLMProvider]] = {
    ProviderType.local: LocalProvider,
    ProviderType.openrouter: OpenRouterProvider,
    ProviderType.anthropic: AnthropicProvider,
    ProviderType.openai: OpenAIProvider,
    ProviderType.venice: VeniceProvider,
    ProviderType.claude_cli: ClaudeCLIProvider,
    ProviderType.codex_cli: CodexCLIProvider,
}

_DISPLAY = {
    ProviderType.local: (
        "Local (Ollama / vLLM / llama.cpp / LM Studio)",
        "http://localhost:11434/v1",
        False,
        False,
    ),
    ProviderType.openrouter: ("OpenRouter", OpenRouterProvider.default_base_url, True, True),
    ProviderType.anthropic: ("Anthropic", AnthropicProvider.default_base_url, True, True),
    ProviderType.openai: ("OpenAI", OpenAIProvider.default_base_url, True, True),
    ProviderType.venice: ("Venice", VeniceProvider.default_base_url, True, True),
    ProviderType.claude_cli: ("Claude subscription (Claude Code)", None, False, True),
    ProviderType.codex_cli: ("ChatGPT subscription (Codex)", None, False, True),
}
_CLI_SHORT_NAMES = {ProviderType.claude_cli: "claude", ProviderType.codex_cli: "codex"}
# Prefilled in the provider form; each must support JSON schema output and tool calling.
_DEFAULT_MODELS = {
    ProviderType.openrouter: "anthropic/claude-sonnet-5.5",
    ProviderType.anthropic: "claude-sonnet-5-5",
    ProviderType.openai: "gpt-6.2-sol",
    ProviderType.venice: "claude-sonnet-5-5",
}


def is_admin_only(type_: str, settings: Settings) -> bool:
    """`local` targets the server's network; the CLIs are open to everyone only inside the sandbox."""
    return type_ == ProviderType.local or (type_ in _CLI_SHORT_NAMES and settings.cli_sandbox != "bwrap")


def build_provider(config: ProviderConfig) -> LLMProvider:
    cls = PROVIDER_CLASSES.get(config.type)
    if cls is None:
        raise ValueError(f"unknown provider type '{config.type}'")
    return cls(config)


def provider_type_infos(settings: Settings) -> list[ProviderTypeInfo]:
    """Metadata for all 7 types; CLI types are available only if enabled in settings and on PATH."""
    infos = []
    for type_, (display, base_url, needs_key, web) in _DISPLAY.items():
        reason = None
        if type_ in _CLI_SHORT_NAMES:
            reason = resolve_binary(_CLI_SHORT_NAMES[type_], settings=settings)[1]
        infos.append(
            ProviderTypeInfo(
                type=type_,
                display_name=display,
                default_base_url=base_url,
                default_model=_DEFAULT_MODELS.get(type_),
                requires_api_key=needs_key,
                supports_web_search=web,
                available=reason is None,
                unavailable_reason=reason,
                admin_only=is_admin_only(type_, settings),
            )
        )
    return infos


__all__ = [
    "AgentResult",
    "LLMProvider",
    "ProviderConfig",
    "ProviderError",
    "Tool",
    "build_provider",
    "is_admin_only",
    "provider_type_infos",
]
