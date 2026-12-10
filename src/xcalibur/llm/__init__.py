"""LLM provider seam. Users bring their own provider; the core never hard-codes one."""

from __future__ import annotations

from xcalibur.llm.base import LLMProvider, ProviderConfig
from xcalibur.llm.errors import LLMConfigError
from xcalibur.llm.presets import ANTHROPIC, OPENAI_COMPATIBLE, PRESETS

SUPPORTED_PROVIDERS = tuple(PRESETS)

# Suggested defaults for `xcalibur init` only; the provider always uses the configured model.
SUGGESTED_MODELS = {name: p.model for name, p in PRESETS.items()}
DEFAULT_KEY_ENVS = {name: p.key_env for name, p in PRESETS.items()}


def create_provider(config: ProviderConfig) -> LLMProvider:
    known = PRESETS.get(config.provider)
    if known is not None and known.adapter == ANTHROPIC:
        from xcalibur.llm.anthropic_provider import AnthropicProvider

        return AnthropicProvider(config)
    if known is not None and known.adapter == OPENAI_COMPATIBLE:
        from xcalibur.llm.openai_compatible import OpenAICompatibleProvider

        return OpenAICompatibleProvider(config)
    raise LLMConfigError(
        f"Unsupported provider {config.provider!r}; available: {', '.join(SUPPORTED_PROVIDERS)}."
    )
