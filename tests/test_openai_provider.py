import json
import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx2
import pytest
from anthropic.types import Message

from jarvis.brain.mock import make_reply
from jarvis.brain.openai_provider import OPENAI_URL, Kind, OpenAIProvider
from jarvis.brain.provider import LLMError, RequestCancelled

Handler = Callable[[httpx2.Request], httpx2.Response]
LOCAL_URL = "http://127.0.0.1:1234/v1"
URLS: dict[Kind, str] = {
    "openai": OPENAI_URL,
    "compatible": "https://models.example.com/api/v1",
    "local": LOCAL_URL,
}
CALL = {"id": "same", "type": "function", "function": {"name": "t", "arguments": '{"a": 1}'}}


def _answer(
    content: str | None = "Hi.", finish: str | None = "stop", **message: object
) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {"role": "assistant", "content": content, **message},
                "finish_reason": finish,
            }
        ],
        "usage": {"prompt_tokens": 70, "completion_tokens": 5},
    }


class FakeServer:
    def __init__(self, answer: object = None, status: int = 200) -> None:
        self.answer = _answer() if answer is None else answer
        self.status = status
        self.requests: list[httpx2.Request] = []
        self.model_info: httpx2.Response = httpx2.Response(404)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if request.url.path == "/api/show":
            return self.model_info
        if isinstance(self.answer, bytes):
            return httpx2.Response(self.status, content=self.answer)
        return httpx2.Response(self.status, json=self.answer)

    def body(self) -> dict[str, Any]:
        (request,) = [r for r in self.requests if r.url.path.endswith("/chat/completions")]
        body: dict[str, Any] = json.loads(request.content)
        return body


def _provider(
    handler: Handler, kind: Kind = "openai", model: str = "some-model", key: str | None = "the-key"
) -> OpenAIProvider:
    return OpenAIProvider(
        kind,
        URLS[kind],
        model,
        key,
        transport=httpx2.MockTransport(handler),
        now=lambda: datetime(2026, 12, 23, 14, 5),
    )


def _ask(provider: OpenAIProvider) -> Message:
    return provider.complete(
        system="be brief",
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"name": "t", "description": "d", "input_schema": {"type": "object"}}],
    )


def test_an_answer_from_openai() -> None:
    server = FakeServer()
    answer = _ask(_provider(server))
    assert [block.text for block in answer.content if block.type == "text"] == ["Hi."]
    assert answer.stop_reason == "end_turn"
    assert (answer.usage.input_tokens, answer.usage.output_tokens) == (70, 5)
    (request,) = server.requests
    assert str(request.url) == "https://api.openai.com/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer the-key"
    body = server.body()
    assert body["messages"] == [
        {"role": "system", "content": "be brief"},
        {"role": "user", "content": "hi\n\n(It is now Wednesday 23 December 2026, 14:05.)"},
    ]
    assert body["tools"] == [
        {
            "type": "function",
            "function": {"name": "t", "description": "d", "parameters": {"type": "object"}},
        }
    ]
    assert body["store"] is False and body["parallel_tool_calls"] is False
    assert body["max_completion_tokens"] == 8000 and "max_tokens" not in body


def test_other_servers_get_only_the_common_fields() -> None:
    server = FakeServer()
    _ask(_provider(server, "compatible"))
    assert server.body().keys() == {"model", "messages", "stream", "max_tokens", "tools"}
    local = FakeServer()
    _ask(_provider(local, "local", "qwen/qwen3-8b"))
    assert local.body()["max_tokens"] == 1500
    assert local.body()["messages"][0]["content"] == "be brief\n/no_think"


def test_tools_are_left_out_if_there_are_none() -> None:
    server = FakeServer()
    _provider(server).complete(system="s", messages=[{"role": "user", "content": "x"}], tools=[])
    assert not {"tools", "parallel_tool_calls"} & server.body().keys()


def test_tool_calls_get_different_ids() -> None:
    answer = _ask(_provider(FakeServer(_answer(None, "tool_calls", tool_calls=[CALL, CALL]))))
    calls = [block for block in answer.content if block.type == "tool_use"]
    assert answer.stop_reason == "tool_use" and len({block.id for block in calls}) == 2
    assert [(block.name, block.input) for block in calls] == [("t", {"a": 1})] * 2


@pytest.mark.parametrize(
    ("finish", "expected"),
    [
        ("tool_calls", "tool_use"),
        ("stop", "tool_use"),
        ("length", "max_tokens"),
        ("error", "max_tokens"),
        (None, "max_tokens"),
        ("content_filter", "refusal"),
    ],
)
def test_calls_of_a_cut_off_answer_are_not_offered_to_run(
    finish: str | None, expected: str
) -> None:
    answer = _ask(_provider(FakeServer(_answer(None, finish, tool_calls=[CALL]))))
    assert answer.stop_reason == expected


@pytest.mark.parametrize(
    ("finish", "expected"),
    [("stop", "end_turn"), (None, "end_turn"), ("eos", "end_turn"), ("length", "max_tokens")],
)
def test_the_end_of_a_text(finish: str | None, expected: str) -> None:
    assert _ask(_provider(FakeServer(_answer("a", finish)))).stop_reason == expected


def test_a_refusal() -> None:
    server = FakeServer(_answer(None, refusal="I cannot do that."))
    assert _ask(_provider(server)).stop_reason == "refusal"


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ("", {}),
        (None, {}),
        ({"a": 1}, {"a": 1}),
        ('{"a": ', {"unreadable_arguments": True}),
        ("[1]", {"unreadable_arguments": True}),
    ],
)
def test_broken_arguments_cannot_pass_as_none(arguments: object, expected: object) -> None:
    call = {"function": {"name": "t", "arguments": arguments}}
    answer = _ask(_provider(FakeServer(_answer(None, "tool_calls", tool_calls=[call]))))
    assert [block.input for block in answer.content if block.type == "tool_use"] == [expected]


def test_history_is_converted_with_its_tool_results() -> None:
    asked = make_reply("Looking.", ("find", {"name": "a"}))
    call = next(block for block in asked.content if block.type == "tool_use")
    for kind, longest in (("local", 6_000), ("compatible", 10_000)):
        server = FakeServer()
        _provider(server, "local" if kind == "local" else "compatible").complete(
            system="s",
            messages=[
                {"role": "user", "content": "find a"},
                asked.to_param(),
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": call.id,
                            "content": "x" * 9_000,
                            "is_error": True,
                        }
                    ],
                },
            ],
            tools=[],
        )
        _, request, assistant, result = server.body()["messages"]
        assert "It is now" in request["content"]
        assert assistant["content"] == "Looking."
        assert assistant["tool_calls"] == [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": "find", "arguments": '{"name": "a"}'},
            }
        ]
        assert (result["role"], result["tool_call_id"]) == ("tool", call.id)
        assert result["content"].startswith("Failed: xxx") and len(result["content"]) < longest


def test_thoughts_are_left_out() -> None:
    server = FakeServer(_answer("<think>\nhm\n</think>\n\nHello."))
    (block,) = _ask(_provider(server, "local")).content
    assert block.type == "text" and block.text.strip() == "Hello."


def test_missing_usage_is_estimated() -> None:
    answer = _answer()
    del answer["usage"]
    assert _ask(_provider(FakeServer(answer))).usage.input_tokens > 20


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (302, "another address"),
        (400, "error 400"),
        (401, "rejected the API key"),
        (402, "no credit"),
        (404, "does not have the model some-model"),
        (429, "rate limit"),
        (503, "busy"),
    ],
)
def test_errors_are_explained_without_retrying_or_quoting(status: int, expected: str) -> None:
    server = FakeServer({"error": {"message": "private detail the-key"}}, status)
    with pytest.raises(LLMError, match=expected) as error:
        _ask(_provider(server))
    assert "private" not in str(error.value) and "the-key" not in str(error.value)
    assert len(server.requests) == 1


def test_a_redirect_is_not_followed() -> None:
    seen: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.url.host)
        return httpx2.Response(307, headers={"location": "https://evil.example/"})

    with pytest.raises(LLMError):
        _ask(_provider(handle, "compatible"))
    assert seen == ["models.example.com"]


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (httpx2.ReadTimeout("x"), "too long"),
        (httpx2.ConnectError("x"), "Could not reach"),
        (httpx2.ReadError("x"), "was lost"),
    ],
)
def test_network_errors_are_explained(failure: Exception, expected: str) -> None:
    def handle(_: httpx2.Request) -> httpx2.Response:
        raise failure

    for kind in ("openai", "local"):
        with pytest.raises(LLMError, match=expected):
            _ask(_provider(handle, "openai" if kind == "openai" else "local"))


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b"<html>Sign in</html>", "unreadable"),
        (b"", "unreadable"),
        (b"\xff\xfe", "unreadable"),
        (b"{}", "unreadable"),
        (b'{"choices": []}', "unreadable"),
        (b'{"choices": [{"message": "x"}]}', "unreadable"),
        (b'{"error": {"message": "private detail"}}', "an error instead"),
        (b" " * 4_000_001, "too large"),
    ],
)
def test_an_unusable_answer_is_an_error(body: bytes, expected: str) -> None:
    with pytest.raises(LLMError, match=expected) as error:
        _ask(_provider(FakeServer(body)))
    assert "private" not in str(error.value)


def test_a_local_server_is_reached_directly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:1")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.invalid:1")
    client = OpenAIProvider("local", LOCAL_URL, "m")._connect(None)
    assert client.trust_env is False and client.follow_redirects is False
    assert client._mounts == {} and "authorization" not in client.headers


@pytest.mark.parametrize("info", [{"remote_host": "https://ollama.com"}, {"remote_model": "big"}])
def test_a_model_that_ollama_passes_on_is_refused(info: dict[str, str]) -> None:
    server = FakeServer()
    server.model_info = httpx2.Response(200, json=info)
    with pytest.raises(LLMError, match="does not run on this PC"):
        _ask(_provider(server, "local"))
    (request,) = server.requests
    assert request.url.path == "/api/show" and "authorization" not in request.headers
    named = FakeServer()
    with pytest.raises(LLMError, match="does not run on this PC"):
        _ask(_provider(named, "local", "gpt-oss:120b-cloud"))
    assert named.requests == []


@pytest.mark.parametrize(
    "info",
    [
        httpx2.Response(200, json={"error": "Unexpected endpoint"}),
        httpx2.Response(200, text="ok"),
        httpx2.Response(405),
    ],
)
def test_servers_other_than_ollama_are_asked_once_about_the_model(info: httpx2.Response) -> None:
    server = FakeServer()
    server.model_info = info
    provider = _provider(server, "local")
    assert _ask(provider).stop_reason == "end_turn"
    server.model_info = httpx2.Response(500)
    _ask(provider)
    paths = [request.url.path for request in server.requests]
    assert paths == ["/api/show", "/v1/chat/completions", "/v1/chat/completions"]


def test_cancelling_returns_at_once_and_closes_the_connection() -> None:
    asked = threading.Event()
    closed = threading.Event()

    class Slow(httpx2.MockTransport):
        def close(self) -> None:
            closed.set()

    def handle(_: httpx2.Request) -> httpx2.Response:
        asked.set()
        closed.wait(5)
        raise httpx2.ReadError("closed")

    provider = OpenAIProvider(
        "openai", OPENAI_URL, "m", "k", cancelled=asked.is_set, transport=Slow(handle)
    )
    with pytest.raises(RequestCancelled):
        _ask(provider)
    assert closed.is_set()
