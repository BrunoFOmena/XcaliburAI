"""Known LLM providers: one table, so the CLI, the configuration rules and the providers agree.

``anthropic`` has its own adapter. Every other entry speaks the OpenAI *Chat Completions*
format, which most providers implement, and differs only in its endpoint, key variable and
capabilities. ``openai-compatible`` is the custom entry: any endpoint, given with
``base_url`` and ``api_key_env`` (a gateway such as OpenRouter or LiteLLM Proxy reaches the
providers that do not use API keys, like Bedrock or Vertex AI).

Suggested models are only the default ``xcalibur init`` offers; they go stale as providers
release models, so check the provider's model list when one is refused.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from urllib.parse import urlsplit

from xcalibur.llm.errors import LLMConfigError

ANTHROPIC = "anthropic"
OPENAI_COMPATIBLE = "openai-compatible"
CUSTOM_KEY_ENV = "XCALIBUR_LLM_API_KEY"


@dataclass(frozen=True)
class ProviderPreset:
    name: str
    label: str
    """Human name, for messages."""
    adapter: str
    """``anthropic`` or ``openai-compatible``: which provider class serves it."""
    key_env: str
    """Standard variable holding the key (the only one a workspace file may use)."""
    model: str
    """Suggested model for ``xcalibur init``; empty when the user must choose."""
    base_url: str | None = None
    """Fixed endpoint; None for the adapter's own default or, in the custom entry, the
    ``base_url`` the user gives."""
    key_required: bool = True
    """False for local servers (Ollama) that accept any key or none."""
    reasoning_effort: bool = False
    """Accepts ``reasoning_effort``; when False the configured effort is not sent."""
    max_tokens_field: str = "max_tokens"
    """Name of the output-length cap in a Chat Completions request."""


PRESETS: dict[str, ProviderPreset] = {
    preset.name: preset
    for preset in (
        ProviderPreset(ANTHROPIC, "Anthropic", ANTHROPIC, "ANTHROPIC_API_KEY", "claude-opus-5-5"),
        ProviderPreset(
            "openai", "OpenAI", OPENAI_COMPATIBLE, "OPENAI_API_KEY", "gpt-6.2-sol",
            base_url="https://api.openai.com/v1", reasoning_effort=True,
            max_tokens_field="max_completion_tokens",
        ),
        ProviderPreset(
            "gemini", "Google Gemini", OPENAI_COMPATIBLE, "GEMINI_API_KEY", "gemini-4-hydrogen",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            reasoning_effort=True,
        ),
        ProviderPreset(
            "mistral", "Mistral", OPENAI_COMPATIBLE, "MISTRAL_API_KEY", "mistral-large-4-0",
            base_url="https://api.mistral.ai/v1",
        ),
        ProviderPreset(
            "groq", "Groq", OPENAI_COMPATIBLE, "GROQ_API_KEY", "llama-3.3-70b-versatile",
            base_url="https://api.groq.com/openai/v1",
        ),
        ProviderPreset(
            "deepseek", "DeepSeek", OPENAI_COMPATIBLE, "DEEPSEEK_API_KEY", "deepseek-flash",
            base_url="https://api.deepseek.com",
        ),
        ProviderPreset(
            "xai", "xAI", OPENAI_COMPATIBLE, "XAI_API_KEY", "grok-4.7",
            base_url="https://api.x.ai/v1",
        ),
        ProviderPreset(
            "openrouter", "OpenRouter", OPENAI_COMPATIBLE, "OPENROUTER_API_KEY",
            "~openai/gpt-sol-latest", base_url="https://openrouter.ai/api/v1",
        ),
        ProviderPreset(
            "ollama", "Ollama (local)", OPENAI_COMPATIBLE, "OLLAMA_API_KEY", "llama3.1",
            base_url="http://localhost:11434/v1", key_required=False, reasoning_effort=True,
        ),
        # A neutral variable: an endpoint of the user's choice must never get a vendor's key
        # (OPENAI_API_KEY) just because nobody named another one (audit of #172).
        ProviderPreset(
            OPENAI_COMPATIBLE, "OpenAI-compatible endpoint", OPENAI_COMPATIBLE,
            CUSTOM_KEY_ENV, "", reasoning_effort=True,
        ),
    )
}


def endpoint_host(url: str) -> str:
    """Host (and port) of an endpoint, for messages: never its user, password, path or
    query, which could carry a credential."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return "invalid URL"
    if not host:
        return "invalid URL"
    if ":" in host:  # IPv6: brackets, so the port is not read as part of the address
        host = f"[{host}]"
    return f"{host}:{port}" if port else host


def check_base_url(url: str, where: str = "base_url") -> str:
    """An endpoint must be an http(s) URL with a host; anything else is refused before a
    request (or a key) goes anywhere. No blanks or control characters (``urlsplit`` would
    silently drop a tab or line break) and no ``user:password@``, which would be saved in
    the configuration file: secrets belong in the key variable."""
    if any(char.isspace() or not char.isprintable() for char in url):
        raise LLMConfigError(
            f"{where} must not contain spaces, tabs, line breaks or other control characters."
        )
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError on a port that is not a number
    except ValueError:
        host = None
        parts = None
    if parts is None or parts.scheme not in ("http", "https") or not host:
        raise LLMConfigError(
            f"{where} must be an http:// or https:// address with a host "
            "(e.g. https://api.example.com/v1 or http://localhost:8000/v1)."
        )
    if parts.username is not None or parts.password is not None:
        raise LLMConfigError(
            f"{where} must not contain a user or password (user:password@): it would be saved "
            "in the configuration file; put the secret in the API key variable instead."
        )
    return url


def sends_key_in_clear(url: str) -> bool:
    """True for plain http to another machine: the key would travel unencrypted."""
    parts = urlsplit(url)
    return parts.scheme == "http" and not _is_loopback(parts.hostname or "")


def _is_loopback(host: str) -> bool:
    """``localhost`` or a loopback IP (127.0.0.0/8, ::1). A DNS name that merely starts with
    ``127.`` (``127.example.org``) is another machine."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
