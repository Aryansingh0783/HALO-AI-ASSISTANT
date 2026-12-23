import json
import threading
from collections.abc import Callable

import anthropic
import httpx2
import pytest

from jarvis.brain import interrupt as interrupt_module
from jarvis.brain.anthropic_provider import AnthropicProvider, build_client
from jarvis.brain.provider import LLMError, RequestCancelled

Handler = Callable[[httpx2.Request], httpx2.Response]


def _provider(handler: Handler) -> AnthropicProvider:
    http_client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    return AnthropicProvider(build_client("test-key", http_client), "claude-opus-5-6")


def _ask(handler: Handler) -> anthropic.types.Message:
    return _provider(handler).complete(
        system="be brief",
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"name": "t", "description": "d", "input_schema": {"type": "object"}}],
    )


def test_request_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://proxy.invalid")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token-for-another-tool")
    monkeypatch.setenv(
        "ANTHROPIC_CUSTOM_HEADERS", "Authorization: Bearer token-for-another-tool\nX-Other: secret"
    )
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-6",
                "content": [{"type": "text", "text": "Hello."}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    assert _ask(handle).stop_reason == "end_turn"
    (request,) = seen
    assert request.url.host == "api.anthropic.com"
    assert request.headers["authorization"] == "Bearer test-key"
    assert "token-for-another-tool" not in str(request.headers.raw)
    assert "x-other" not in request.headers
    assert request.extensions["timeout"]["read"] == 30
    body = json.loads(request.content)
    assert body["output_config"] == {"effort": "low"}
    assert body["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    assert not {"thinking", "temperature", "top_p", "top_k"} & set(body)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, "error 400"),
        (401, "key was rejected"),
        (403, "does not have access"),
        (404, "claude-opus-5-6 was not found"),
        (429, "rate limit"),
        (529, "error 529"),
    ],
)
def test_api_errors_are_explained_without_retrying(status: int, expected: str) -> None:
    attempts: list[int] = []

    def handle(_: httpx2.Request) -> httpx2.Response:
        attempts.append(status)
        body = {"type": "error", "error": {"type": "x", "message": "private detail"}}
        return httpx2.Response(status, json=body, headers={"retry-after": "3600"})

    with pytest.raises(LLMError, match=expected) as error:
        _ask(handle)
    assert "private detail" not in str(error.value)
    assert len(attempts) == 1


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (httpx2.ReadTimeout("slow"), "too long"),
        (httpx2.ConnectError("down"), "Could not reach"),
    ],
)
def test_network_errors_are_explained(failure: Exception, expected: str) -> None:
    def handle(_: httpx2.Request) -> httpx2.Response:
        raise failure

    with pytest.raises(LLMError, match=expected):
        _ask(handle)


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("text/html", b"<html>Sign in</html>"),
        ("application/json", b'{"id": "msg_1", "cont'),
        ("application/json", b""),
        ("application/json", b"\xff\xfe\x9d"),
        ("application/json", b'{"ok": 1}'),
        ("application/json", b'{"usage": {"input_tokens": 1, "output_tokens": 1}}'),
    ],
)
def test_unreadable_answer_is_explained(content_type: str, body: bytes) -> None:
    def handle(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=body, headers={"content-type": content_type})

    with pytest.raises(LLMError, match="unreadable"):
        _ask(handle)


def test_interrupt_does_not_wait_for_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def handle(_: httpx2.Request) -> httpx2.Response:
        release.wait(5)
        return httpx2.Response(500)

    def interrupt(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(interrupt_module, "wait", interrupt)
    try:
        with pytest.raises(KeyboardInterrupt):
            _ask(handle)
    finally:
        release.set()


def test_cancelling_does_not_wait_for_the_network() -> None:
    release = threading.Event()

    def handle(_: httpx2.Request) -> httpx2.Response:
        release.wait(5)
        return httpx2.Response(500)

    provider = _provider(handle)
    provider._cancelled = lambda: True
    try:
        with pytest.raises(RequestCancelled):
            provider.complete(system="", messages=[], tools=[])
        assert not release.is_set()
    finally:
        release.set()
