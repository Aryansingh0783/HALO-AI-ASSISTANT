import json
import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

import httpx2
import pytest
from anthropic.types import Message

from jarvis.brain import ollama_provider
from jarvis.brain.mock import make_reply
from jarvis.brain.ollama_provider import OllamaProvider
from jarvis.brain.provider import LLMError, RequestCancelled

Handler = Callable[[httpx2.Request], httpx2.Response]
DONE = {"message": {"content": ""}, "done": True, "done_reason": "stop"}


class FakeOllama:
    def __init__(self, *lines: object, **info: object) -> None:
        self.lines = list(lines) or [{"message": {"content": "Hi."}}, DONE]
        self.info = {"capabilities": ["completion", "tools", "thinking"], **info}
        self.requests: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "127.0.0.1"
        if request.url.path == "/api/version":
            return httpx2.Response(200, json={})
        self.requests.append((request.url.path, json.loads(request.content)))
        if request.url.path == "/api/show":
            return httpx2.Response(200, json=self.info)
        lines = [line if isinstance(line, str) else json.dumps(line) for line in self.lines]
        return httpx2.Response(200, text="\n".join(lines))

    def sent(self, path: str) -> list[dict[str, Any]]:
        return [body for sent_to, body in self.requests if sent_to == path]


def _provider(handler: Handler, model: str = "qwen3:8b") -> OllamaProvider:
    return OllamaProvider(
        model, transport=httpx2.MockTransport(handler), now=lambda: datetime(2026, 12, 23, 14, 5)
    )


def _ask(provider: OllamaProvider) -> Message:
    return provider.complete(
        system="be brief",
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"name": "t", "description": "d", "input_schema": {"type": "object"}}],
    )


def test_an_answer_is_put_together_from_the_stream() -> None:
    ollama = FakeOllama(
        {"message": {"content": "It is "}},
        {"message": {"content": "two."}},
        {**DONE, "prompt_eval_count": 70, "eval_count": 5},
    )
    answer = _ask(_provider(ollama))
    assert [block.text for block in answer.content if block.type == "text"] == ["It is two."]
    assert answer.stop_reason == "end_turn"
    assert (answer.usage.input_tokens, answer.usage.output_tokens) == (70, 5)
    (body,) = ollama.sent("/api/chat")
    assert body["model"] == "qwen3:8b" and body["think"] is False and body["stream"] is True
    assert body["options"]["num_ctx"] > 8_000
    assert body["messages"] == [
        {"role": "system", "content": "be brief"},
        {
            "role": "user",
            "content": "hi",
        },
    ]
    assert body["tools"][0]["function"] == {
        "name": "t",
        "description": "d",
        "parameters": {"type": "object"},
    }


def test_tool_calls_get_different_ids() -> None:
    call = {"function": {"name": "t", "arguments": {"a": 1}}}
    ollama = FakeOllama({"message": {"content": "", "tool_calls": [call, call]}}, DONE)
    answer = _ask(_provider(ollama))
    calls = [block for block in answer.content if block.type == "tool_use"]
    assert answer.stop_reason == "tool_use" and len({block.id for block in calls}) == 2
    assert [(block.name, block.input) for block in calls] == [("t", {"a": 1})] * 2


def test_calls_in_a_cut_off_answer_are_not_offered_to_run() -> None:
    call = {"function": {"name": "t", "arguments": {}}}
    ollama = FakeOllama(
        {"message": {"tool_calls": [call]}, "done": True, "done_reason": "length"},
    )
    assert _ask(_provider(ollama)).stop_reason == "max_tokens"


def test_history_is_converted_with_its_tool_results() -> None:
    ollama = FakeOllama()
    asked = make_reply("Looking.", ("find", {"name": "a"}))
    call = next(block for block in asked.content if block.type == "tool_use")
    _provider(ollama).complete(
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
    _, _, assistant, result = ollama.sent("/api/chat")[0]["messages"]
    assert assistant == {
        "role": "assistant",
        "content": "Looking.",
        "tool_calls": [{"function": {"name": "find", "arguments": {"name": "a"}}}],
    }
    assert (result["role"], result["tool_name"]) == ("tool", "find")
    assert result["content"].startswith("Failed: xxx") and len(result["content"]) < 6_000


def test_thinking_is_only_mentioned_to_models_that_can() -> None:
    ollama = FakeOllama(capabilities=["tools"])
    _ask(_provider(ollama))
    assert "think" not in ollama.sent("/api/chat")[0]


@pytest.mark.parametrize(
    ("model", "info", "message"),
    [
        ("gpt-oss:120b-cloud", {}, "does not run on this PC"),
        ("kimi:cloud", {}, "does not run on this PC"),
        ("renamed", {"remote_host": "https://ollama.com:443"}, "does not run on this PC"),
        ("renamed", {"remote_model": "big"}, "does not run on this PC"),
        ("gemma", {"capabilities": ["completion"]}, "cannot use tools"),
        ("odd", {"capabilities": 5}, "unreadable"),
    ],
)
def test_nothing_is_sent_to_a_model_that_is_unsuitable(
    model: str, info: dict[str, object], message: str
) -> None:
    ollama = FakeOllama(**info)
    with pytest.raises(LLMError, match=message):
        _ask(_provider(ollama, model))
    assert ollama.sent("/api/chat") == []


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        ([{"message": {"content": "It is"}}], "cut off"),
        (["not json"], "unreadable"),
        ([{"error": "private detail"}], "failed"),
    ],
)
def test_a_broken_stream_is_an_error(lines: list[object], message: str) -> None:
    with pytest.raises(LLMError, match=message) as error:
        _ask(_provider(FakeOllama(*lines)))
    assert "private" not in str(error.value)


@pytest.mark.parametrize(
    ("outcome", "message"),
    [
        (404, "ollama pull qwen3:8b"),
        (500, "error 500"),
        (302, "error 302"),
        (httpx2.ConnectError("x"), "not running"),
        (httpx2.ConnectTimeout("x"), "not running"),
        (httpx2.ReadTimeout("x"), "too long"),
        (httpx2.ReadError("x"), "was lost"),
    ],
)
def test_problems_are_explained(outcome: int | Exception, message: str) -> None:
    def handle(_: httpx2.Request) -> httpx2.Response:
        if isinstance(outcome, Exception):
            raise outcome
        return httpx2.Response(outcome, headers={"location": "https://example.com"})

    with pytest.raises(LLMError, match=message):
        _ask(_provider(handle))


def test_it_can_answer_once_ollama_has_been_started() -> None:
    ollama = FakeOllama()
    running = False

    def handle(request: httpx2.Request) -> httpx2.Response:
        if not running:
            raise httpx2.ConnectError("x")
        return ollama(request)

    provider = _provider(handle)
    with pytest.raises(LLMError):
        _ask(provider)
    running = True
    assert _ask(provider).stop_reason == "end_turn"


def test_a_proxy_from_the_environment_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:1")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.invalid:1")
    client = OllamaProvider("qwen3:8b")._client
    assert client.trust_env is False and client.follow_redirects is False
    assert client._mounts == {}


def test_cancelling_returns_at_once_and_closes_the_stream() -> None:
    closed = threading.Event()
    started = threading.Event()

    class Endless(httpx2.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            for _ in range(500):
                started.set()
                yield b'{"message": {"content": "a"}}\n'
                time.sleep(0.01)

        def close(self) -> None:
            closed.set()

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/show":
            return httpx2.Response(200, json={"capabilities": ["tools"]})
        return httpx2.Response(200, stream=Endless())

    provider = OllamaProvider(
        "qwen3:8b", cancelled=started.is_set, transport=httpx2.MockTransport(handle)
    )
    with pytest.raises(RequestCancelled):
        _ask(provider)
    assert closed.wait(2)


def test_the_model_is_loaded_early_and_unloaded_at_the_end() -> None:
    ollama = FakeOllama()
    provider = _provider(ollama)
    provider.preload("be brief", [{"name": "t", "input_schema": {"type": "object"}}])
    deadline = time.monotonic() + 5
    while not ollama.sent("/api/chat"):
        assert time.monotonic() < deadline
        time.sleep(0.005)
    _ask(provider)
    provider.close()
    load, asked = ollama.sent("/api/chat")
    [unload] = ollama.sent("/api/generate")
    # Another context size would make Ollama load the model a second time.
    assert load["options"] == {**asked["options"], "num_predict": 1}
    assert load["messages"][0] == asked["messages"][0] and load["think"] is False
    assert load["tools"][0]["function"]["name"] == "t"
    assert load["keep_alive"] == "60m" and unload["keep_alive"] == 0


def test_closing_after_ollama_was_stopped_is_quiet() -> None:
    ollama = FakeOllama()
    unloads: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/generate":
            unloads.append("tried")
            raise httpx2.ConnectError("x")
        return ollama(request)

    provider = _provider(handle)
    _ask(provider)
    provider.close()
    assert unloads == ["tried"]


def test_cancelling_before_the_first_word_closes_the_connection() -> None:
    asked = threading.Event()
    closed = threading.Event()

    class Slow(httpx2.MockTransport):
        def close(self) -> None:
            closed.set()

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/show":
            return httpx2.Response(200, json={"capabilities": ["tools"]})
        asked.set()
        closed.wait(5)
        raise httpx2.ReadError("closed")

    provider = OllamaProvider("qwen3:8b", cancelled=asked.is_set, transport=Slow(handle))
    with pytest.raises(RequestCancelled):
        _ask(provider)
    assert closed.is_set()


def test_only_the_newest_request_carries_the_time() -> None:
    ollama = FakeOllama()
    _provider(ollama).complete(
        system="s",
        messages=[
            {"role": "user", "content": "what day is it"},
            {"role": "assistant", "content": "Friday"},
            {"role": "user", "content": "and tomorrow?"},
        ],
        tools=[],
    )
    _, first, _, last = ollama.sent("/api/chat")[0]["messages"]
    assert first["content"] == "what day is it"
    assert last["content"] == "and tomorrow?\n\n(It is now Wednesday 23 December 2026, 14:05.)"


def test_the_model_is_loaded_as_soon_as_ollama_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ollama_provider, "_RETRY_S", 0.01)
    ollama = FakeOllama()
    refused: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        if len(refused) < 3:
            refused.append(request.url.path)
            raise httpx2.ConnectError("refused")
        return ollama(request)

    provider = _provider(handle)
    provider.preload("be brief", [])
    deadline = time.monotonic() + 5
    while not ollama.sent("/api/chat") and time.monotonic() < deadline:
        time.sleep(0.005)
    assert refused == ["/api/version"] * 3 and len(ollama.sent("/api/chat")) == 1
    provider.close()
