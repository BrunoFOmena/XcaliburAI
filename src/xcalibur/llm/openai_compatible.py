"""Any provider that speaks the OpenAI Chat Completions format, behind LLMProvider.

One adapter serves OpenAI, Gemini, Mistral, Groq, DeepSeek, xAI, OpenRouter, local servers
(Ollama, LM Studio, vLLM) and any other compatible endpoint: the presets in
``xcalibur.llm.presets`` only fix the endpoint, the key variable and a few capabilities.

The API key is read from an environment variable at call time and is never stored,
logged or put in an error message.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

from xcalibur.llm.base import Completion, Message, ProviderConfig, ToolCall, ToolSpec
from xcalibur.llm.errors import (
    LLMAuthError,
    LLMConfigError,
    LLMConnectionError,
    LLMError,
    LLMRateLimitError,
    LLMRefusalError,
)
from xcalibur.llm.presets import OPENAI_COMPATIBLE, PRESETS, ProviderPreset, endpoint_host

INSTALL_HINT = "pip install 'xcalibur-ai[openai]'"
# Sent when the endpoint needs no key (a local server): the SDK refuses an empty one.
NO_KEY = "no-key"
# A tool call whose arguments are not a JSON object keeps them under this name: the tool's
# input model forbids unknown fields, so the call fails with an error the model can read
# and correct, instead of running with defaults or stopping the agent.
INVALID_ARGUMENTS = "invalid_json_arguments"
TOOL_ERROR_PREFIX = "Error: "
# Non-standard fields of a tool call that must go back with it. Only these: a provider with
# strict request validation may refuse other fields it sent itself (audit of #172).
# extra_content: Gemini's thought_signature.
ECHOED_TOOL_CALL_FIELDS = ("extra_content",)


def _sdk():
    try:
        import openai
    except ImportError:  # pragma: no cover - exercised only without the extra
        raise LLMConfigError(f"The OpenAI SDK is not installed: {INSTALL_HINT}") from None
    return openai


class OpenAICompatibleProvider:
    def __init__(self, config: ProviderConfig, client: Any | None = None) -> None:
        known = PRESETS.get(config.provider)
        if known is None or known.adapter != OPENAI_COMPATIBLE:
            raise LLMConfigError(
                f"OpenAICompatibleProvider cannot serve provider {config.provider!r}."
            )
        if not config.model:
            raise LLMConfigError("No model configured; run 'xcalibur init'.")
        if not (config.base_url or known.base_url):
            raise LLMConfigError(
                f"Provider {OPENAI_COMPATIBLE!r} needs base_url, the endpoint's address "
                "(e.g. http://localhost:8000/v1); run 'xcalibur init'."
            )
        self.config = config
        self.preset: ProviderPreset = known
        self._client = client

    @property
    def api_key_env(self) -> str:
        return self.config.api_key_env or self.preset.key_env

    @property
    def base_url(self) -> str:
        return self.config.base_url or self.preset.base_url or ""

    @property
    def label(self) -> str:
        """Who answers, for messages: the provider's name, or the custom endpoint's host."""
        if self.preset.name == OPENAI_COMPATIBLE or self.config.base_url:
            return endpoint_host(self.base_url)
        return self.preset.label

    @property
    def client(self) -> Any:
        if self._client is None:
            openai = _sdk()
            key = os.environ.get(self.api_key_env)
            if not key and self.preset.key_required:
                raise LLMConfigError(
                    f"Environment variable {self.api_key_env} is not set. Export your "
                    f"{self.preset.label} API key in it; the key is never written to the "
                    "configuration."
                )
            self._client = openai.OpenAI(
                api_key=key or NO_KEY,
                base_url=self.base_url,
                max_retries=self.config.max_retries,
                timeout=self.config.timeout,
            )
        return self._client

    # -- public API -------------------------------------------------------------------

    def complete(self, messages: list[Message]) -> str:
        return self.generate(messages).text

    def generate(self, messages: list[Message], tools: list[ToolSpec] | None = None) -> Completion:
        request = self._request(messages, tools)
        client = self.client
        with self._errors():
            response = client.chat.completions.create(**request)
        return self._completion(response)

    def stream_text(self, messages: list[Message]) -> Iterator[str]:
        request = self._request(messages, None)
        client = self.client
        refused: str | None = None
        with self._errors():
            for chunk in client.chat.completions.create(**request, stream=True):
                for choice in chunk.choices or ():
                    delta = choice.delta
                    if delta is not None and getattr(delta, "refusal", None):
                        refused = delta.refusal
                    if delta is not None and delta.content:
                        yield delta.content
                    if choice.finish_reason == "content_filter":
                        refused = refused or "content filter"
        if refused is not None:  # raised after a partial stream, like the Anthropic provider
            raise LLMRefusalError(f"The model declined the request ({_one_line(refused)}).")

    # -- internals --------------------------------------------------------------------

    def _request(self, messages: list[Message], tools: list[ToolSpec] | None) -> dict[str, Any]:
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        turns = [part for m in messages if m.role != "system" for part in _turns(m)]
        if not turns:
            raise LLMError("At least one user message is required.")
        if system:
            turns.insert(0, {"role": "system", "content": system})
        request: dict[str, Any] = {
            "model": self.config.model,
            "messages": turns,
            self.preset.max_tokens_field: self.config.max_tokens,
        }
        if self.config.effort and self.preset.reasoning_effort:
            request["reasoning_effort"] = self.config.effort
        if tools:
            request["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                    },
                }
                for t in tools
            ]
        return request

    def _completion(self, response: Any) -> Completion:
        choices = getattr(response, "choices", None) or []
        if not choices:
            raise LLMError(f"{self.label} returned an answer without choices.")
        choice = choices[0]
        message = choice.message
        refusal = getattr(message, "refusal", None)
        if refusal or choice.finish_reason == "content_filter":
            reason = f" ({_one_line(refusal)})" if refusal else " (content filter)"
            raise LLMRefusalError(f"The model declined the request{reason}.")
        calls = [
            _tool_call(call, index)
            for index, call in enumerate(message.tool_calls or ())
            if getattr(call, "type", "function") == "function"
        ]
        return Completion(
            text=message.content or "",
            tool_calls=calls,
            stop_reason=choice.finish_reason,
            model=getattr(response, "model", None),
        )

    def _errors(self) -> _ErrorMapper:
        return _ErrorMapper(self)


def _turns(message: Message) -> list[dict[str, Any]]:
    """One conversation turn in Chat Completions messages. Tool results are messages of
    their own (role ``tool``), sent before the user's text, if any."""
    if message.tool_results:
        out: list[dict[str, Any]] = [
            {
                "role": "tool",
                "tool_call_id": result.tool_call_id,
                "content": (TOOL_ERROR_PREFIX if result.is_error else "") + result.content,
            }
            for result in message.tool_results
        ]
        if message.content:
            out.append({"role": "user", "content": message.content})
        return out
    if message.tool_calls:
        return [
            {
                "role": "assistant",
                "content": message.content or None,
                "tool_calls": [
                    {
                        **call.provider_data,
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(call.input, ensure_ascii=False),
                        },
                    }
                    for call in message.tool_calls
                ],
            }
        ]
    return [{"role": message.role, "content": message.content}]


def _tool_call(call: Any, index: int) -> ToolCall:
    raw = call.function.arguments or "{}"
    try:
        arguments = json.loads(raw)
    except json.JSONDecodeError:
        arguments = None
    if not isinstance(arguments, dict):
        arguments = {INVALID_ARGUMENTS: raw}
    # Fields beyond the standard ones (Gemini's extra_content with its thought signature)
    # must go back with the call, or the provider refuses the next request.
    sent = getattr(call, "model_extra", None) or {}
    extra = {name: sent[name] for name in ECHOED_TOOL_CALL_FIELDS if name in sent}
    # Some endpoints leave the id empty; the result must still point at its call.
    return ToolCall(
        id=call.id or f"call_{index}", name=call.function.name, input=arguments,
        provider_data=extra,
    )


def _one_line(text: str, limit: int = 200) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _server_message(exc: Any) -> str:
    """The server's own explanation. The SDK finds it only in ``{"error": {...}}``; Gemini
    wraps that object in a list, which leaves just "Error code: 503"."""
    body = getattr(exc, "body", None)
    if isinstance(body, list) and body:
        body = body[0]
    if isinstance(body, dict):
        error = body.get("error", body)
        message = error.get("message") if isinstance(error, dict) else error
        if isinstance(message, str) and message.strip():
            return message
    return str(getattr(exc, "message", exc))


class _ErrorMapper:
    """Translate SDK exceptions into LLM errors with clear, secret-free messages."""

    def __init__(self, provider: OpenAICompatibleProvider) -> None:
        self.provider = provider

    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc is None or isinstance(exc, LLMError):
            return False
        openai = _sdk()
        p = self.provider
        cfg = p.config
        who = p.label
        if isinstance(exc, openai.AuthenticationError | openai.PermissionDeniedError):
            raise LLMAuthError(
                f"{who} rejected the API key in {p.api_key_env} (HTTP {exc.status_code}). "
                "Check that the key is valid and allowed to use this model."
            ) from exc
        if isinstance(exc, openai.NotFoundError):
            raise LLMConfigError(
                f"{who} answered 404: model {cfg.model!r} was not found or is not available "
                "to this key, or the base URL is wrong."
            ) from exc
        if isinstance(exc, openai.RateLimitError):
            raise LLMRateLimitError(
                f"{who} usage limit reached after {cfg.max_retries} retries; "
                "try again later or raise your limits."
            ) from exc
        if isinstance(exc, openai.APITimeoutError):
            raise LLMConnectionError(
                f"{who} did not answer within {cfg.timeout:g}s "
                f"(after {cfg.max_retries} retries)."
            ) from exc
        if isinstance(exc, openai.APIConnectionError):
            raise LLMConnectionError(
                f"Could not reach {who} after {cfg.max_retries} retries; "
                "check the network or the base URL."
            ) from exc
        if isinstance(exc, openai.APIStatusError):
            raise LLMError(
                f"{who} returned HTTP {exc.status_code}: {self._redact(_server_message(exc))}"
            ) from exc
        return False

    def _redact(self, text: str) -> str:
        """A server may quote the request back; never let the key through."""
        text = _one_line(text, 500)
        key = os.environ.get(self.provider.api_key_env)
        return text.replace(key, "***") if key and len(key) >= 8 else text
