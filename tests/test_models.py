import json
import threading
from typing import Any

import httpx2
import pytest

from jarvis import credentials
from jarvis.brain.anthropic_provider import AnthropicProvider
from jarvis.brain.ollama_provider import OllamaProvider
from jarvis.brain.openai_provider import OpenAIProvider
from jarvis.brain.provider import LLMError, RequestCancelled
from jarvis.config import Settings
from jarvis.services import models
from tests.conftest import FakeVault


def _settings(**changes: object) -> Settings:
    return Settings().model_copy(update=changes)


class Server:
    def __init__(self, reply: object, status: int = 200) -> None:
        self.reply = reply
        self.status = status
        self.requests: list[httpx2.Request] = []
        self.transport = httpx2.MockTransport(self._answer)

    def _answer(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if request.url.path == "/api/show":
            return httpx2.Response(200, json={"capabilities": ["tools"]})
        return httpx2.Response(self.status, json=self.reply)


def test_the_chosen_model_is_opened() -> None:
    assert isinstance(models.open_provider(Settings()), OllamaProvider)
    assert isinstance(
        models.open_provider(_settings(llm_provider="anthropic"), key="k"), AnthropicProvider
    )
    for provider in ("openai", "compatible"):
        opened = models.open_provider(_settings(llm_provider=provider), key="k")
        assert isinstance(opened, OpenAIProvider) and opened._key == "k"
    local = _settings(llm_provider="local_server", local_server_model="m")
    opened = models.open_provider(local)
    assert isinstance(opened, OpenAIProvider) and opened._key is None


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"llm_provider": "anthropic"}, "No Anthropic API key"),
        ({"llm_provider": "openai"}, "No API key for OpenAI"),
        ({"llm_provider": "compatible"}, "No API key for https://openrouter.ai"),
        ({"llm_provider": "local_server"}, "Choose the model"),
        ({"llm_provider": "openai", "local_only": True}, "Device only is on"),
    ],
)
def test_what_is_missing_is_said(changes: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        models.open_provider(_settings(**changes))
    with pytest.raises(LLMError, match=message):
        models.test_model(_settings(**changes))


def test_device_only_wins_over_a_given_key() -> None:
    with pytest.raises(ValueError, match="Device only"):
        models.open_provider(_settings(llm_provider="openai", local_only=True), key="k")


def test_each_service_gets_its_own_key(vault: FakeVault) -> None:
    credentials.save_key("anthropic", "key-a")
    credentials.save_key("openai", "key-o")
    credentials.save_key("compatible", "key-c")
    credentials.save_key("local", "key-l")
    expected = {
        "ollama": None,
        "anthropic": "key-a",
        "openai": "key-o",
        "compatible": "key-c",
        "local_server": "key-l",
    }
    for provider, key in expected.items():
        assert models.provider_key(_settings(llm_provider=provider)) == key
    moved = _settings(llm_provider="compatible", compatible_url="https://other.example.com/v1")
    assert models.provider_key(moved) is None
    moved = _settings(llm_provider="local_server", local_server_url="http://127.0.0.1:9/v1")
    assert models.provider_key(moved) is None


def test_models_of_ollama_that_run_elsewhere_are_not_listed() -> None:
    server = Server(
        {
            "models": [
                {"name": "qwen3:8b"},
                {"name": "Gemma"},
                {"name": "big:cloud"},
                {"name": "renamed", "remote_host": "https://ollama.com"},
                {"name": "bad name"},
                {},
            ]
        }
    )
    assert models.list_models(Settings(), transport=server.transport) == ["Gemma", "qwen3:8b"]
    assert str(server.requests[0].url) == "http://127.0.0.1:11434/api/tags"


@pytest.mark.parametrize(
    ("provider", "url"),
    [
        ("openai", "https://api.openai.com/v1/models"),
        ("compatible", "https://openrouter.ai/api/v1/models"),
        ("local_server", "http://127.0.0.1:1234/v1/models"),
    ],
)
def test_models_of_a_chat_completions_server(provider: str, url: str) -> None:
    for service in ("openai", "compatible", "local"):
        credentials.save_key(service, "the-key")
    server = Server({"data": [{"id": "b"}, {"id": "a"}, {"id": "a"}]})
    settings = _settings(llm_provider=provider)
    assert models.list_models(settings, transport=server.transport) == ["a", "b"]
    (request,) = server.requests
    assert (str(request.url), request.headers["authorization"]) == (url, "Bearer the-key")


def test_models_of_anthropic() -> None:
    credentials.save_key("anthropic", "the-key")
    entry = {"type": "model", "display_name": "x", "created_at": "2026-01-01T00:00:00Z"}
    reply = {"data": [{"id": "claude-a", **entry}], "has_more": False}
    server = Server({**reply, "first_id": "claude-a", "last_id": "claude-a"})
    settings = _settings(llm_provider="anthropic")
    assert models.list_models(settings, transport=server.transport) == ["claude-a"]
    assert server.requests[0].url.host == "api.anthropic.com"
    for status, message in ((401, "rejected"), (500, "error 500")):
        failing = Server({"error": {"message": "private"}}, status)
        with pytest.raises(LLMError, match=message):
            models.list_models(settings, transport=failing.transport)
        assert len(failing.requests) == 1


@pytest.mark.parametrize(
    ("reply", "status", "message"),
    [
        ({"data": []}, 200, "No models were listed|no list of models"),
        ({"x": 1}, 200, "no list of models"),
        ("text", 200, "no list of models"),
        ({}, 404, "no list of models"),
        ({}, 500, "busy"),
    ],
)
def test_a_server_without_a_usable_list(reply: object, status: int, message: str) -> None:
    server = Server(reply, status)
    settings = _settings(llm_provider="local_server")
    with pytest.raises(LLMError, match=message):
        models.list_models(settings, transport=server.transport)


def _completion(content: str) -> dict[str, Any]:
    return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}


def test_the_test_asks_the_model_once() -> None:
    server = Server(_completion("OK"))
    settings = _settings(llm_provider="local_server", local_server_model="m")
    assert models.test_model(settings, transport=server.transport) >= 1
    chats = [r for r in server.requests if r.url.path.endswith("/chat/completions")]
    assert len(chats) == 1 and json.loads(chats[0].content)["model"] == "m"
    with pytest.raises(LLMError, match="nothing"):
        models.test_model(settings, transport=Server(_completion("")).transport)


def test_listing_can_be_stopped() -> None:
    release = threading.Event()

    def handle(_: httpx2.Request) -> httpx2.Response:
        release.wait(5)
        return httpx2.Response(500)

    try:
        with pytest.raises(RequestCancelled):
            models.list_models(
                Settings(), cancelled=lambda: True, transport=httpx2.MockTransport(handle)
            )
    finally:
        release.set()
