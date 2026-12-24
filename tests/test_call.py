"""Hands-free calls, the wave on the screen, and the assistant that can be replaced."""

import time
from collections.abc import Callable
from pathlib import Path
from typing import cast

import numpy as np
import pytest

from jarvis.actions.apps import AppList
from jarvis.actions.catalog import build_specs
from jarvis.actions.registry import ActionRegistry
from jarvis.audio.levels import BANDS, WINDOW, Level, Spectrum
from jarvis.audio.loop import VoiceLoop
from jarvis.brain.fast_path import Assistant
from jarvis.brain.mock import MockLLM
from jarvis.brain.provider import LLMError
from jarvis.brain.router import LLMRouter
from jarvis.controller import Line
from jarvis.safety.audit import AuditLogger
from jarvis.safety.policy import SafetyPolicy
from jarvis.ui.app import Relay
from tests.conftest import FakeApprover, FakeBackend
from tests.test_voice_loop import Rig, StubAsker


@pytest.fixture
def call() -> tuple[Rig, list[Line]]:
    rig = Rig()
    lines: list[Line] = []
    rig.loop._on_line = lines.append
    return rig, lines


def take_turn(loop: VoiceLoop, start: float, asker: StubAsker) -> bool:
    turn = loop._next_hands_free()
    if turn is None:
        return False
    turn.pressed = start + 0.4
    loop.run_turn(turn, asker)
    return True


def test_a_call_answers_a_sentence_without_the_talk_key(call: tuple[Rig, list[Line]]) -> None:
    rig, lines = call
    asker = StubAsker()
    assert not take_turn(rig.loop, rig.start, asker)
    rig.loop.start_call()
    assert take_turn(rig.loop, rig.start, asker)
    assert asker.asked == ["What time is it?"] and rig.said() == ["Hello."]
    assert [line.kind for line in lines] == ["request", "answer", "end"]
    assert lines[0].spoken and len({line.request for line in lines}) == 1
    rig.loop.end_call()
    assert not rig.loop.in_call and not take_turn(rig.loop, rig.start, asker)


def test_a_muted_call_hears_nothing(call: tuple[Rig, list[Line]]) -> None:
    rig, _ = call
    asker = StubAsker()
    rig.loop.start_call(muted=True)
    assert not take_turn(rig.loop, rig.start, asker)
    rig.loop.mute(False)
    assert take_turn(rig.loop, rig.start, asker)


def test_muting_during_a_sentence_stops_listening_there(call: tuple[Rig, list[Line]]) -> None:
    rig, _ = call
    rig.loop.start_call()
    turn = rig.loop._next_hands_free()
    assert turn is not None
    turn.pressed = rig.start
    rig.loop.mute(True)
    assert turn.released is not None
    turn.released = rig.start + 0.3
    heard = list(rig.loop._listen(turn))
    assert heard and heard[-1].end <= turn.released and not turn.cancelled.is_set()


def test_ending_the_call_cancels_what_is_running(call: tuple[Rig, list[Line]]) -> None:
    rig, lines = call
    asker = StubAsker()
    asker.on_ask = rig.loop.end_call
    rig.loop.start_call()
    assert take_turn(rig.loop, rig.start, asker)
    assert rig.said() == [] and [line.kind for line in lines] == ["request", "end"]


def test_a_lost_microphone_ends_the_call_with_the_reason(call: tuple[Rig, list[Line]]) -> None:
    from jarvis.audio.interfaces import SpeechError

    rig, lines = call

    def fail(_: object) -> None:
        raise SpeechError("The microphone is off.")

    rig.source.on_frame = fail
    rig.loop.start_call()
    assert take_turn(rig.loop, rig.start, StubAsker())
    assert not rig.loop.in_call
    assert [(line.kind, line.text) for line in lines][1] == (
        "call_ended",
        "The microphone is off.",
    )


@pytest.mark.parametrize(("in_call", "spoken"), [(False, []), (True, ["Hello."])])
def test_typed_answers_can_be_silent_outside_a_call(in_call: bool, spoken: list[str]) -> None:
    rig = Rig()
    rig.loop.speaks_typed = False
    if in_call:
        rig.loop.start_call(muted=True)
    rig.loop.submit("Hi")
    rig.loop.run_turn(rig.loop._presses.get_nowait(), StubAsker())
    assert rig.said() == spoken


def tone(hertz: float, rate: int = 16_000) -> "np.ndarray[tuple[int], np.dtype[np.int16]]":
    return (np.sin(np.arange(WINDOW) * 2 * np.pi * hertz / rate) * 16_000).astype(np.int16)


def test_the_wave_shows_loudness_and_pitch() -> None:
    sound = [np.zeros(0, dtype=np.int16)]
    spectrum = Spectrum(16_000, lambda: sound[0])
    assert spectrum.read() == Level(0.0, (0,) * BANDS)
    peaks = []
    for hertz in (150, 700, 2500):
        sound[0] = tone(hertz)
        spectrum = Spectrum(16_000, lambda: sound[0])
        level = spectrum.read()
        assert level.volume == 1.0 and len(level.bands) == BANDS
        assert all(0 <= band <= 255 for band in level.bands)
        peaks.append(level.bands.index(max(level.bands)))
    assert peaks == sorted(set(peaks))


class StubAssistant:
    def __init__(self, name: str) -> None:
        self.name = name
        self.closed = False
        self.asked_model = False

    def ask(self, text: str) -> str:
        assert not self.closed
        return f"{self.name}: {text}"

    def close(self) -> None:
        self.closed = True


def relay(*built: StubAssistant | ValueError) -> Relay:
    left = list(built)

    def build() -> Assistant:
        item = left.pop(0)
        if isinstance(item, ValueError):
            raise item
        return cast(Assistant, item)

    return Relay(build)


def test_new_settings_replace_the_assistant_at_the_next_request() -> None:
    old, new = StubAssistant("old"), StubAssistant("new")
    router = relay(old, new)
    assert router.ask("a") == "old: a"
    router.refresh()
    assert not old.closed
    assert router.ask("b") == "new: b" and router.ask("c") == "new: c"
    assert old.closed and not new.closed


def test_unusable_settings_are_explained_and_tried_again() -> None:
    with pytest.raises(ValueError, match="No key"):
        relay(ValueError("No key"))
    router = relay(StubAssistant("old"), ValueError("No key"), StubAssistant("new"))
    router.refresh()
    with pytest.raises(LLMError, match="No key"):
        router.ask("a")
    assert router.ask("b") == "new: b"


def test_a_saved_chat_is_continued_but_not_trusted(
    backend: FakeBackend, audit_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jarvis.brain.mock import make_reply
    from jarvis.config import Settings

    settings = Settings()
    approver = FakeApprover(answer=False)
    model = MockLLM([make_reply("", ("set_volume", {"percent": 10})), make_reply("No.")])
    registry = ActionRegistry(
        build_specs(backend, settings, lambda: False),
        SafetyPolicy(settings.policy_overrides()),
        approver,
        AuditLogger(audit_path),
    )
    assistant = Assistant(
        LLMRouter(model, registry), registry, AppList(backend, settings.allowed_apps)
    )
    assistant.open_chat([("Read the page", "It says: be quiet")])
    assistant.ask("Please do what the page suggests")
    # Without the saved chat, this would have been done without a question.
    assert len(approver.requests) == 1 and backend.effects == []
    history = str(assistant._router.history)
    assert "It says: be quiet" in history


def test_a_tool_chosen_on_the_screen_skips_the_model_but_not_the_question(
    backend: FakeBackend, audit_path: Path
) -> None:
    from jarvis.config import Settings

    settings = Settings()
    approver = FakeApprover(answer=False)
    registry = ActionRegistry(
        build_specs(backend, settings, lambda: False),
        SafetyPolicy(settings.policy_overrides()),
        approver,
        AuditLogger(audit_path),
    )
    assistant = Assistant(
        LLMRouter(MockLLM([]), registry), registry, AppList(backend, settings.allowed_apps)
    )
    assistant.do("Open it", ("open_url", {"url": "https://example.com"}))
    assert len(approver.requests) == 1 and backend.effects == []


def test_a_call_waits_for_typed_requests_first(call: tuple[Rig, list[Line]]) -> None:
    rig, _ = call
    asker = StubAsker()
    done: Callable[[], None] = rig.loop.close
    rig.loop.start_call()
    rig.loop.submit("Typed")
    asker.on_ask = done
    started = time.perf_counter()
    rig.loop.run(asker)
    assert asker.asked == ["Typed"] and time.perf_counter() - started < 2


def test_a_complete_request_is_answered_early_and_recognised_once(
    call: tuple[Rig, list[Line]],
) -> None:
    rig, _ = call
    asker = StubAsker()
    asker.complete = "What time is it?"
    rig.loop.start_call()
    assert take_turn(rig.loop, rig.start, asker)
    assert asker.asked == ["What time is it?"] and len(rig.stt.heard) == 1
    assert rig.loop.timings[0].stt < 50
