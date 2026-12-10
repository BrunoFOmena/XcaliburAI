"""OpenAICompatibleProvider against the real SDK with a simulated HTTP transport (no network)."""

import json

import httpx2
import openai
import pytest

from xcalibur.llm import SUPPORTED_PROVIDERS, create_provider
from xcalibur.llm.base import Message, ProviderConfig, ToolCall, ToolResult, ToolSpec
from xcalibur.llm.errors import (
    LLMAuthError,
    LLMConfigError,
    LLMConnectionError,
    LLMError,
    LLMRateLimitError,
    LLMRefusalError,
)
from xcalibur.llm.openai_compatible import (
    INVALID_ARGUMENTS,
    NO_KEY,
    TOOL_ERROR_PREFIX,
    OpenAICompatibleProvider,
)
from xcalibur.llm.presets import ANTHROPIC, OPENAI_COMPATIBLE, PRESETS

SECRET = "sk-test-SECRET-123456"


def completion(content="", tool_calls=None, finish_reason="stop", refusal=None, model="m-1"):
    message = {"role": "assistant", "content": content, "refusal": refusal}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    }


def call(id_, name, arguments):
    return {"id": id_, "type": "function", "function": {"name": name, "arguments": arguments}}


def error(status, text, headers=None):
    body = {"error": {"message": text, "type": "error", "code": None}}
    return httpx2.Response(status, json=body, headers=headers or {})


def sse(*chunks):
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx2.Response(200, text=body, headers={"content-type": "text/event-stream"})


def chunk(content=None, finish_reason=None, refusal=None):
    delta = {}
    if content is not None:
        delta["content"] = content
    if refusal is not None:
        delta["refusal"] = refusal
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "m-1",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }


class Server:
    """Records requests and replies with queued responses."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        reply = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, dict):
            return httpx2.Response(200, json=reply)
        return reply

    def body(self, i=-1):
        return json.loads(self.requests[i].content)


def provider(server, retries=0, name="gemini", **cfg):
    cfg.setdefault("model", "m-1")
    config = ProviderConfig(provider=name, max_retries=retries, **cfg)
    client = openai.OpenAI(
        api_key=SECRET,
        base_url="http://compatible.test/v1",
        max_retries=retries,
        http_client=openai.DefaultHttpxClient(transport=httpx2.MockTransport(server)),
    )
    return OpenAICompatibleProvider(config, client=client)


CHAT = [
    Message(role="system", content="You are XcaliburAI."),
    Message(role="system", content="Be brief."),
    Message(role="user", content="hello"),
]
TOOL = ToolSpec(
    "list_runs",
    "List the runs.",
    {"type": "object", "properties": {"limit": {"type": "integer"}}},
)


def test_every_preset_is_a_supported_provider():
    assert set(SUPPORTED_PROVIDERS) == set(PRESETS)
    for name, known in PRESETS.items():
        assert known.adapter in (ANTHROPIC, OPENAI_COMPATIBLE)
        assert known.key_env.isupper()
        if name != OPENAI_COMPATIBLE:
            assert known.model, f"{name} needs a suggested model"
        if known.adapter == OPENAI_COMPATIBLE and name != OPENAI_COMPATIBLE:
            assert known.base_url.startswith(("https://", "http://localhost"))


@pytest.mark.parametrize("name", [n for n, p in PRESETS.items() if p.adapter == OPENAI_COMPATIBLE
                                  and n != OPENAI_COMPATIBLE])
def test_create_provider_serves_each_preset(name):
    made = create_provider(ProviderConfig(name, "m-1"))
    assert isinstance(made, OpenAICompatibleProvider)
    assert made.base_url == PRESETS[name].base_url
    assert made.api_key_env == PRESETS[name].key_env


def test_complete_sends_one_system_message_and_returns_text():
    server = Server(completion("Hi."))
    assert provider(server).complete(CHAT) == "Hi."
    body = server.body()
    assert body["model"] == "m-1"
    assert body["max_tokens"] == 16000
    assert body["messages"] == [
        {"role": "system", "content": "You are XcaliburAI.\n\nBe brief."},
        {"role": "user", "content": "hello"},
    ]
    assert server.requests[0].headers["authorization"] == f"Bearer {SECRET}"
    assert str(server.requests[0].url) == "http://compatible.test/v1/chat/completions"


def test_openai_uses_max_completion_tokens():
    server = Server(completion("ok"))
    provider(server, name="openai").complete(CHAT)
    body = server.body()
    assert body["max_completion_tokens"] == 16000 and "max_tokens" not in body


@pytest.mark.parametrize("name, sent", [("gemini", True), ("openai", True), ("mistral", False),
                                         ("groq", False)])
def test_effort_is_sent_only_where_the_provider_takes_it(name, sent):
    server = Server(completion("ok"))
    provider(server, name=name, effort="high").complete(CHAT)
    assert ("reasoning_effort" in server.body()) is sent
    if sent:
        assert server.body()["reasoning_effort"] == "high"


def test_no_effort_by_default():
    server = Server(completion("ok"))
    provider(server).complete(CHAT)
    assert "reasoning_effort" not in server.body()


def test_generate_sends_tools_and_returns_tool_calls():
    server = Server(
        completion(
            "Let me look.",
            [call("c1", "list_runs", '{"limit": 2}'), call("c2", "list_runs", "{}")],
            finish_reason="tool_calls",
        )
    )
    result = provider(server).generate(CHAT, [TOOL])
    assert result.text == "Let me look."
    assert result.tool_calls == [
        ToolCall("c1", "list_runs", {"limit": 2}),
        ToolCall("c2", "list_runs", {}),
    ]
    assert result.stop_reason == "tool_calls" and result.model == "m-1"
    assert server.body()["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "list_runs",
                "description": "List the runs.",
                "parameters": TOOL.input_schema,
            },
        }
    ]


def test_null_content_with_tool_calls_is_empty_text():
    server = Server(completion(None, [call("c1", "list_runs", "{}")], "tool_calls"))
    assert provider(server).generate(CHAT, [TOOL]).text == ""


@pytest.mark.parametrize("arguments", ["{not json", "[1, 2]", '"text"'])
def test_arguments_that_are_not_an_object_reach_the_tool_as_an_error(arguments):
    server = Server(completion("", [call("c1", "list_runs", arguments)], "tool_calls"))
    (made,) = provider(server).generate(CHAT, [TOOL]).tool_calls
    assert made.input == {INVALID_ARGUMENTS: arguments}


def test_empty_arguments_and_missing_ids_are_tolerated():
    server = Server(completion("", [call("", "list_runs", ""), call("", "list_runs", "{}")],
                               "tool_calls"))
    calls = provider(server).generate(CHAT, [TOOL]).tool_calls
    assert [c.id for c in calls] == ["call_0", "call_1"]
    assert calls[0].input == {}


def test_tool_turns_become_assistant_tool_calls_and_tool_messages():
    server = Server(completion("Two runs."))
    history = [
        Message(role="user", content="list runs"),
        Message(
            role="assistant",
            content="Checking.",
            tool_calls=(ToolCall("c1", "list_runs", {"limit": 2, "name": "ação"}),),
        ),
        Message(
            role="user",
            tool_results=(
                ToolResult("c1", '{"runs": 2}'),
                ToolResult("c2", '{"error": "boom"}', is_error=True),
            ),
            content="and then?",
        ),
    ]
    provider(server).generate(history, [TOOL])
    messages = server.body()["messages"]
    assert messages[1] == {
        "role": "assistant",
        "content": "Checking.",
        "tool_calls": [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "list_runs", "arguments": '{"limit": 2, "name": "ação"}'},
            }
        ],
    }
    assert messages[2:] == [
        {"role": "tool", "tool_call_id": "c1", "content": '{"runs": 2}'},
        {"role": "tool", "tool_call_id": "c2", "content": TOOL_ERROR_PREFIX + '{"error": "boom"}'},
        {"role": "user", "content": "and then?"},
    ]


def test_tool_call_without_text_sends_null_content():
    server = Server(completion("ok"))
    history = [
        Message(role="user", content="go"),
        Message(role="assistant", tool_calls=(ToolCall("c1", "list_runs", {}),)),
        Message(role="user", tool_results=(ToolResult("c1", "{}"),)),
    ]
    provider(server).generate(history, [TOOL])
    assert server.body()["messages"][1]["content"] is None


def test_only_system_messages_is_an_error():
    with pytest.raises(LLMError, match="user message"):
        provider(Server(completion("x"))).complete([Message(role="system", content="s")])


def test_stream_text_yields_deltas():
    server = Server(sse(chunk("Hel"), chunk("lo"), chunk(finish_reason="stop")))
    assert list(provider(server).stream_text(CHAT)) == ["Hel", "lo"]
    assert server.body()["stream"] is True


@pytest.mark.parametrize(
    "last", [chunk(finish_reason="content_filter"), chunk(refusal="I can't help with that.")]
)
def test_refusal_during_stream_raises_after_partial_text(last):
    stream = provider(Server(sse(chunk("Part"), last))).stream_text(CHAT)
    assert next(stream) == "Part"
    with pytest.raises(LLMRefusalError):
        next(stream)


@pytest.mark.parametrize(
    "answer, detail",
    [
        (completion(None, refusal="I can't help with that."), "I can't help with that."),
        (completion("", finish_reason="content_filter"), "content filter"),
    ],
)
def test_refusal_raises(answer, detail):
    with pytest.raises(LLMRefusalError, match=detail):
        provider(Server(answer)).generate(CHAT)


def test_answer_without_choices_is_an_error():
    answer = {**completion("x"), "choices": []}
    with pytest.raises(LLMError, match="without choices"):
        provider(Server(answer)).generate(CHAT)


def test_auth_error_is_clear_and_never_contains_the_key():
    server = Server(error(401, f"Incorrect API key provided: {SECRET}"))
    with pytest.raises(LLMAuthError) as info:
        provider(server).complete(CHAT)
    assert "GEMINI_API_KEY" in str(info.value) and "Google Gemini" in str(info.value)
    assert SECRET not in str(info.value)


def test_auth_error_while_streaming():
    with pytest.raises(LLMAuthError):
        list(provider(Server(error(403, "forbidden"))).stream_text(CHAT))


def test_other_http_errors_never_echo_the_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    server = Server(error(400, f"bad request with key={SECRET}"))
    with pytest.raises(LLMError) as info:
        provider(server).complete(CHAT)
    assert "HTTP 400" in str(info.value) and SECRET not in str(info.value)


def test_unknown_model_is_a_config_error():
    with pytest.raises(LLMConfigError, match="'m-1'"):
        provider(Server(error(404, "model not found"))).complete(CHAT)


def test_rate_limit_is_retried_a_bounded_number_of_times():
    server = Server(error(429, "slow down", {"retry-after-ms": "1"}))
    with pytest.raises(LLMRateLimitError, match="after 2 retries"):
        provider(server, retries=2).complete(CHAT)
    assert len(server.requests) == 3


def test_network_failure_becomes_connection_error():
    server = Server(httpx2.ConnectError("down"))
    with pytest.raises(LLMConnectionError, match="Google Gemini"):
        provider(server).complete(CHAT)


def test_custom_endpoint_is_named_by_its_host():
    server = Server(httpx2.ConnectError("down"))
    made = provider(server, name=OPENAI_COMPATIBLE, base_url="http://llm.lab:8000/v1")
    with pytest.raises(LLMConnectionError, match=r"llm\.lab:8000"):
        made.complete(CHAT)


def test_missing_key_names_the_variable(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    made = create_provider(ProviderConfig("gemini", "m-1"))
    with pytest.raises(LLMConfigError, match="GEMINI_API_KEY is not set"):
        made.complete(CHAT)


def test_key_and_endpoint_come_from_the_configuration(monkeypatch):
    monkeypatch.setenv("MY_KEY", SECRET)
    made = create_provider(
        ProviderConfig(OPENAI_COMPATIBLE, "m-1", api_key_env="MY_KEY",
                       base_url="http://llm.lab:8000/v1")
    )
    client = made.client
    assert client.api_key == SECRET
    assert str(client.base_url) == "http://llm.lab:8000/v1/"


def test_a_local_server_needs_no_key(monkeypatch):
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    client = create_provider(ProviderConfig("ollama", "llama3.1")).client
    assert client.api_key == NO_KEY
    assert str(client.base_url).startswith("http://localhost:11434/v1")


def test_custom_endpoint_needs_a_base_url():
    with pytest.raises(LLMConfigError, match="needs base_url"):
        create_provider(ProviderConfig(OPENAI_COMPATIBLE, "m-1"))


def test_no_model_is_a_config_error():
    with pytest.raises(LLMConfigError, match="No model"):
        create_provider(ProviderConfig("gemini", ""))


def test_the_adapter_refuses_the_anthropic_provider():
    with pytest.raises(LLMConfigError, match="cannot serve"):
        OpenAICompatibleProvider(ProviderConfig("anthropic", "claude-opus-5-5"))


@pytest.mark.parametrize(
    "body",
    [[{"error": {"code": 503, "message": "High demand.", "status": "UNAVAILABLE"}}],  # Gemini
     {"error": {"message": "High demand.", "type": "server_error"}}],
)
def test_server_errors_carry_the_servers_explanation(body):
    server = Server(httpx2.Response(503, json=body))
    with pytest.raises(LLMError, match=r"HTTP 503: High demand\."):
        provider(server).complete(CHAT)


def test_extra_fields_of_a_tool_call_go_back_with_it():
    """Gemini refuses the next request when a call's thought signature is dropped (#171)."""
    signed = {**call("c1", "list_runs", "{}"),
              "extra_content": {"google": {"thought_signature": "sig-abc"}}}
    server = Server(completion("", [signed], "tool_calls"), completion("Done."))
    made = provider(server)
    (got,) = made.generate(CHAT, [TOOL]).tool_calls
    assert got.provider_data == {"extra_content": {"google": {"thought_signature": "sig-abc"}}}
    assert "sig-abc" not in repr(got)
    history = [*CHAT, Message(role="assistant", tool_calls=(got,)),
               Message(role="user", tool_results=(ToolResult("c1", "{}"),))]
    made.generate(history, [TOOL])
    sent = server.body()["messages"][2]["tool_calls"][0]
    assert sent["extra_content"] == {"google": {"thought_signature": "sig-abc"}}
    assert sent["id"] == "c1" and sent["function"]["name"] == "list_runs"


def test_a_call_without_extra_fields_sends_none():
    server = Server(completion("", [call("c1", "list_runs", "{}")], "tool_calls"))
    (got,) = provider(server).generate(CHAT, [TOOL]).tool_calls
    assert got.provider_data == {}


def test_only_known_extra_fields_go_back_with_a_call():
    """A strict provider may refuse other fields it sent itself (audit of #172)."""
    sent = {**call("c1", "list_runs", "{}"), "index": 0, "vendor_debug": {"x": 1},
            "extra_content": {"google": {"thought_signature": "sig"}}}
    server = Server(completion("", [sent], "tool_calls"))
    (got,) = provider(server).generate(CHAT, [TOOL]).tool_calls
    assert got.provider_data == {"extra_content": {"google": {"thought_signature": "sig"}}}


def test_the_custom_provider_uses_a_neutral_key_variable():
    assert PRESETS[OPENAI_COMPATIBLE].key_env == "XCALIBUR_LLM_API_KEY"
