"""The same LLMProvider contract, checked on every adapter (#171).

Each case runs against the Anthropic adapter and the OpenAI-compatible one, both on their
real SDK with a simulated HTTP transport (no network). Only how a wire answer is written
differs between them (the ``Wire`` classes); what the agents see must not.
"""

import json

import anthropic
import httpx2
import openai
import pytest

from xcalibur.llm.anthropic_provider import AnthropicProvider
from xcalibur.llm.base import Message, ProviderConfig, ToolCall, ToolResult, ToolSpec
from xcalibur.llm.errors import (
    LLMAuthError,
    LLMConfigError,
    LLMConnectionError,
    LLMRateLimitError,
    LLMRefusalError,
)
from xcalibur.llm.openai_compatible import OpenAICompatibleProvider

SECRET = "sk-contract-SECRET-123456"
TOOL = ToolSpec("list_runs", "List the runs.", {"type": "object", "properties": {}})
CHAT = [Message(role="system", content="Be brief."), Message(role="user", content="hello")]


class AnthropicWire:
    name = "anthropic"
    key_env = "ANTHROPIC_API_KEY"

    def provider(self, transport, retries=0):
        client = anthropic.Anthropic(
            api_key=SECRET, base_url="http://anthropic.test", max_retries=retries,
            http_client=anthropic.DefaultHttpxClient(transport=transport),
        )
        config = ProviderConfig("anthropic", "claude-opus-5-5", max_retries=retries,
                                refusal_fallback=False)
        return AnthropicProvider(config, client=client)

    def answer(self, text="", calls=(), refused=False):
        content = [{"type": "text", "text": text}] if text else []
        content += [{"type": "tool_use", "id": i, "name": n, "input": a} for i, n, a in calls]
        stop = "refusal" if refused else ("tool_use" if calls else "end_turn")
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": content, "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        })

    def error(self, status):
        body = {"type": "error", "error": {"type": "error", "message": f"key {SECRET}"}}
        return httpx2.Response(status, json=body, headers={"retry-after-ms": "1"})

    def stream(self, parts):
        events = [("message_start", {"type": "message_start", "message": {
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 0}}}),
            ("content_block_start", {"type": "content_block_start", "index": 0,
                                     "content_block": {"type": "text", "text": ""}})]
        events += [("content_block_delta", {"type": "content_block_delta", "index": 0,
                                            "delta": {"type": "text_delta", "text": p}})
                   for p in parts]
        events += [("content_block_stop", {"type": "content_block_stop", "index": 0}),
                   ("message_delta", {"type": "message_delta",
                                      "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                      "usage": {"output_tokens": 1}}),
                   ("message_stop", {"type": "message_stop"})]
        body = "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events)
        return httpx2.Response(200, text=body, headers={"content-type": "text/event-stream"})


class CompatibleWire:
    name = "gemini"
    key_env = "GEMINI_API_KEY"

    def provider(self, transport, retries=0):
        client = openai.OpenAI(
            api_key=SECRET, base_url="http://compatible.test/v1", max_retries=retries,
            http_client=openai.DefaultHttpxClient(transport=transport),
        )
        config = ProviderConfig("gemini", "m-1", max_retries=retries)
        return OpenAICompatibleProvider(config, client=client)

    def answer(self, text="", calls=(), refused=False):
        message = {"role": "assistant", "content": text or None,
                   "refusal": "no" if refused else None}
        if calls:
            message["tool_calls"] = [
                {"id": i, "type": "function",
                 "function": {"name": n, "arguments": json.dumps(a)}} for i, n, a in calls
            ]
        finish = "tool_calls" if calls else "stop"
        return httpx2.Response(200, json={
            "id": "c", "object": "chat.completion", "created": 0, "model": "m-1",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        })

    def error(self, status):
        body = {"error": {"message": f"key {SECRET}", "type": "error", "code": None}}
        return httpx2.Response(status, json=body, headers={"retry-after-ms": "1"})

    def stream(self, parts):
        def chunk(delta, finish=None):
            return {"id": "c", "object": "chat.completion.chunk", "created": 0, "model": "m-1",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        chunks = [chunk({"content": p}) for p in parts] + [chunk({}, "stop")]
        body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        return httpx2.Response(200, text=body, headers={"content-type": "text/event-stream"})


@pytest.fixture(params=[AnthropicWire(), CompatibleWire()], ids=lambda w: w.name)
def wire(request):
    return request.param


def serve(wire, *replies, retries=0):
    queue = list(replies)
    seen = []

    def handler(request):
        seen.append(request)
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    return wire.provider(httpx2.MockTransport(handler), retries), seen


def test_text_answer(wire):
    made, _ = serve(wire, wire.answer("Hi."))
    result = made.generate(CHAT)
    assert result.text == "Hi." and result.tool_calls == []


def test_tool_calls_come_back_as_tool_calls(wire):
    made, _ = serve(wire, wire.answer("Looking.", [("c1", "list_runs", {"limit": 1}),
                                                   ("c2", "list_runs", {})]))
    result = made.generate(CHAT, [TOOL])
    assert result.text == "Looking."
    assert result.tool_calls == [ToolCall("c1", "list_runs", {"limit": 1}),
                                 ToolCall("c2", "list_runs", {})]


def test_a_full_tool_round_trip_is_accepted(wire):
    made, seen = serve(wire, wire.answer("Two runs."))
    history = [
        *CHAT,
        Message(role="assistant", tool_calls=(ToolCall("c1", "list_runs", {}),)),
        Message(role="user", tool_results=(ToolResult("c1", '{"runs": 2}'),
                                           ToolResult("c2", '{"e": 1}', is_error=True))),
    ]
    assert made.generate(history, [TOOL]).text == "Two runs."
    sent = seen[0].content.decode()
    assert '\\"runs\\": 2' in sent or '"runs": 2' in sent


def test_streaming_yields_the_text(wire):
    made, _ = serve(wire, wire.stream(["Hel", "lo"]))
    assert "".join(made.stream_text(CHAT)) == "Hello"


def test_refusal(wire):
    made, _ = serve(wire, wire.answer("", refused=True))
    with pytest.raises(LLMRefusalError):
        made.generate(CHAT)


@pytest.mark.parametrize("status", [401, 403])
def test_auth_error_names_the_variable_never_the_key(wire, status):
    made, _ = serve(wire, wire.error(status))
    with pytest.raises(LLMAuthError) as info:
        made.complete(CHAT)
    assert wire.key_env in str(info.value) and SECRET not in str(info.value)


def test_unknown_model(wire):
    made, _ = serve(wire, wire.error(404))
    with pytest.raises(LLMConfigError):
        made.complete(CHAT)


def test_rate_limit_after_bounded_retries(wire):
    made, seen = serve(wire, wire.error(429), retries=1)
    with pytest.raises(LLMRateLimitError):
        made.complete(CHAT)
    assert len(seen) == 2


def test_network_failure(wire):
    made, _ = serve(wire, httpx2.ConnectError("down"))
    with pytest.raises(LLMConnectionError):
        made.complete(CHAT)
