"""Seeing the screen: the tool, the models that look, and what is never kept."""

import base64
import json
from pathlib import Path
from threading import Event
from typing import Any

import anthropic
import httpx2
import pytest

from halo.actions.catalog import build_specs
from halo.actions.look import LookParams, look_at_screen_spec
from halo.actions.registry import ActionRegistry
from halo.actions.windows import _area
from halo.brain.anthropic_provider import AnthropicProvider
from halo.brain.eyes import NO_EYES, Eyes
from halo.brain.fast_path import Assistant
from halo.brain.mock import MockLLM, make_reply
from halo.brain.ollama_provider import OllamaProvider
from halo.brain.openai_provider import OpenAIProvider
from halo.brain.provider import LLMError, RequestCancelled
from halo.brain.router import LLMRouter
from halo.config import Settings
from halo.safety.audit import AuditLogger
from halo.safety.policy import Refusal, RiskTier, SafetyPolicy
from tests.conftest import INCOGNITO, FakeApprover, FakeBackend

PICTURE = base64.b64encode(b"a picture").decode()
SEEN = "A cat sleeps on a red sofa."


class Rig:
    def __init__(self, backend: FakeBackend, audit_path: Path, **changes: object) -> None:
        settings = Settings().model_copy(update={"read_screen": True, **changes})
        self.questions: list[tuple[bytes, str]] = []
        self.problem = ""
        self.approver = FakeApprover()
        self.registry = ActionRegistry(
            build_specs(backend, settings, lambda: False, look=self.look),
            SafetyPolicy(settings.policy_overrides(), full_control=settings.full_control),
            self.approver,
            AuditLogger(audit_path),
        )
        self.llm = MockLLM([make_reply("From the model.")])
        self.router = LLMRouter(self.llm, self.registry)
        self.assistant = Assistant(self.router, self.registry)

    def look(self, picture: bytes, question: str) -> str:
        self.questions.append((picture, question))
        if self.problem:
            raise LLMError(self.problem)
        return SEEN


@pytest.mark.parametrize(
    "text",
    [
        "What's on my screen?",
        "Hey Halo, can you see my screen?",
        "what do you see",
        "Look at my screen",
        "Describe the screen for me",
        "What am I looking at?",
        "tell me what's on the screen",
    ],
)
def test_it_looks_at_once_when_asked(backend: FakeBackend, audit_path: Path, text: str) -> None:
    rig = Rig(backend, audit_path)
    assert rig.assistant.ask(text) == SEEN
    assert backend.pictures == ["screen"] and rig.llm.requests == []


def test_it_also_looks_after_halo_asked_something(backend: FakeBackend, audit_path: Path) -> None:
    rig = Rig(backend, audit_path)
    rig.router._provider = MockLLM([make_reply("Hey! What's up?")])
    assert rig.assistant.ask("hi there").endswith("?")
    assert rig.assistant.ask("What's on my screen?") == SEEN


def test_neither_the_picture_nor_what_it_shows_is_logged(
    backend: FakeBackend, audit_path: Path
) -> None:
    rig = Rig(backend, audit_path)
    args = {"question": "Which animal is there?", "part": "window"}
    result = rig.registry.execute("look_at_screen", args, transcript="which animal is there")
    assert result.ok and result.private == SEEN
    assert backend.pictures == [backend.active_window()]
    log = audit_path.read_text("ascii")
    assert "look_at_screen" in log
    assert not any(word in log for word in ("cat", "animal", "picture", PICTURE))


def test_the_model_learns_what_was_seen(backend: FakeBackend, audit_path: Path) -> None:
    rig = Rig(backend, audit_path)
    rig.assistant.ask("What's on my screen?")
    history = json.dumps(rig.router.history)
    assert SEEN in history and PICTURE not in history


def test_nothing_is_looked_at_while_something_private_is_open(
    backend: FakeBackend, audit_path: Path
) -> None:
    rig = Rig(backend, audit_path)
    backend.open_windows.append(INCOGNITO)
    assert "private" in rig.assistant.ask("What's on my screen?")
    assert backend.pictures == [] and rig.questions == []
    # It opens while the picture is taken.
    backend.open_windows.remove(INCOGNITO)
    backend.on_picture = lambda: backend.open_windows.append(INCOGNITO)
    assert "private" in rig.assistant.ask("What's on my screen?")
    assert rig.questions == []


def test_full_control_has_no_such_limit(backend: FakeBackend, audit_path: Path) -> None:
    rig = Rig(backend, audit_path, full_control=True, llm_provider="anthropic")
    backend.open_windows.append(INCOGNITO)
    assert rig.assistant.ask("What's on my screen?") == SEEN
    assert rig.approver.requests == []


def test_a_picture_only_leaves_the_pc_after_approval(
    backend: FakeBackend, audit_path: Path
) -> None:
    rig = Rig(backend, audit_path, llm_provider="anthropic")
    rig.approver.answer = False
    assert "Not approved" in rig.assistant.ask("What's on my screen?")
    assert backend.pictures == [] and rig.questions == []
    assert [request.tier for request in rig.approver.requests] == [RiskTier.SENSITIVE]


def test_it_says_how_to_allow_looking(backend: FakeBackend, audit_path: Path) -> None:
    rig = Rig(backend, audit_path, read_screen=False)
    assert "Desktop access" in rig.assistant.ask("What's on my screen?")
    assert backend.pictures == []


def test_a_problem_of_the_model_is_said(backend: FakeBackend, audit_path: Path) -> None:
    rig = Rig(backend, audit_path)
    rig.problem = NO_EYES
    assert rig.assistant.ask("What's on my screen?") == NO_EYES


def _ollama(name: str, capabilities: list[str], bodies: list[Any]) -> OllamaProvider:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/show":
            if not capabilities:
                return httpx2.Response(404, json={"error": "not found"})
            return httpx2.Response(200, json={"capabilities": capabilities})
        bodies.append(json.loads(request.content))
        line = {"message": {"content": SEEN}, "done": True, "done_reason": "stop"}
        return httpx2.Response(200, text=json.dumps(line))

    return OllamaProvider(name, transport=httpx2.MockTransport(handle))


def test_a_second_local_model_looks_if_the_chosen_one_cannot() -> None:
    main: list[Any] = []
    helper: list[Any] = []
    blind = _ollama("qwen3:8b", ["completion", "tools"], main)
    eyes = Eyes(blind, _ollama("qwen3-vl:4b-instruct", ["completion", "vision"], helper))
    assert eyes.look(b"a picture", "What is there?") == SEEN
    assert main == []
    asked = helper[0]["messages"][-1]
    assert asked["images"] == [PICTURE] and asked["content"].startswith("What is there?")

    seeing = _ollama("gemma3:4b", ["completion", "tools", "vision"], main)
    eyes = Eyes(seeing, _ollama("qwen3-vl:4b-instruct", ["completion", "vision"], []))
    assert eyes.look(b"a picture", "What is there?") == SEEN
    assert main[0]["messages"][-1]["images"] == [PICTURE]


def test_a_missing_model_is_explained() -> None:
    eyes = Eyes(_ollama("qwen3:8b", ["completion", "tools"], []), _ollama("x:1b", [], []))
    with pytest.raises(LLMError, match="Download Screen vision"):
        eyes.look(b"a picture", "What is there?")


def test_the_helper_looks_although_the_main_model_is_missing() -> None:
    helper = _ollama("qwen3-vl:4b-instruct", ["completion", "vision"], [])
    assert Eyes(_ollama("qwen3:8b", [], []), helper).look(b"a picture", "What is it?") == SEEN


@pytest.mark.parametrize(
    ("stop", "message"), [("max_tokens", "couldn't finish"), ("refusal", "did not want")]
)
def test_half_an_answer_is_not_passed_on(stop: Any, message: str) -> None:
    with pytest.raises(LLMError, match=message):
        Eyes(MockLLM([make_reply("A cat and a cat and", stop=stop)])).look(b"a picture", "What?")


def test_a_cancelled_look_is_no_crash(backend: FakeBackend, audit_path: Path) -> None:
    def cancelled(*_: object) -> str:
        raise RequestCancelled

    result = look_at_screen_spec(backend, cancelled, stays_here=True).handler(
        LookParams(question="What is there?")
    )
    assert not result.ok and result.message == "Cancelled."


def test_stop_also_works_while_ollama_does_not_answer() -> None:
    stuck = Event()

    def handle(_: httpx2.Request) -> httpx2.Response:
        stuck.wait(10)
        return httpx2.Response(500)

    provider = OllamaProvider(
        "a:1b", cancelled=lambda: True, transport=httpx2.MockTransport(handle)
    )
    with pytest.raises(RequestCancelled):
        provider.can_see()
    stuck.set()


def test_a_model_that_cannot_see_is_not_asked() -> None:
    asked: list[Any] = []
    blind = [_ollama(name, ["completion", "tools"], asked) for name in ("a:1b", "b:1b")]
    with pytest.raises(LLMError, match="does not understand pictures"):
        Eyes(*blind).look(b"a picture", "What is there?")
    assert asked == []


def test_the_picture_reaches_openai() -> None:
    bodies: list[Any] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        choice = {"message": {"role": "assistant", "content": SEEN}, "finish_reason": "stop"}
        return httpx2.Response(200, json={"choices": [choice]})

    url = "https://api.openai.com/v1"
    provider = OpenAIProvider("openai", url, "m", "k", transport=httpx2.MockTransport(handle))
    assert Eyes(provider).look(b"a picture", "What is there?") == SEEN
    picture, question = bodies[0]["messages"][-1]["content"]
    assert picture["image_url"]["url"] == f"data:image/png;base64,{PICTURE}"
    assert question == {"type": "text", "text": "What is there?"}


def test_the_picture_reaches_claude_without_any_tools() -> None:
    bodies: list[Any] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "m",
                "content": [{"type": "text", "text": SEEN}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    http = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handle))
    client = anthropic.Anthropic(api_key="k", http_client=http)
    assert Eyes(AnthropicProvider(client, "m")).look(b"a picture", "What is there?") == SEEN
    assert "tools" not in bodies[0] and "tool_choice" not in bodies[0]
    assert bodies[0]["messages"][0]["content"][0]["source"]["data"] == PICTURE


def test_the_part_of_the_screen_that_a_window_is_on() -> None:
    left = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    right = {"left": 1920, "top": 0, "width": 1000, "height": 800}
    screens = [left, right]
    assert _area(screens, (1900, 10, 2500, 700), whole_screen=True) == right
    # A maximized window reaches over the edges.
    assert _area(screens, (-8, -8, 1928, 1048), whole_screen=False) == {
        "left": 0,
        "top": 0,
        "width": 1920,
        "height": 1048,
    }
    assert _area(screens, None, whole_screen=True) == left
    for box in (None, (-900, 0, -100, 50)):
        with pytest.raises(Refusal):
            _area(screens, box, whole_screen=False)
