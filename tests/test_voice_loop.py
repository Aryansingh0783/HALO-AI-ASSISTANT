import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest

from jarvis.actions.apps import AppList, open_app_spec
from jarvis.actions.registry import ActionRegistry
from jarvis.actions.system import get_time_spec
from jarvis.audio.devices import AudioDeviceError
from jarvis.audio.interfaces import Clip, SpeechError
from jarvis.audio.loop import (
    AnnouncedApproval,
    Turn,
    TurnTimings,
    VoiceLoop,
    is_stop_phrase,
    summarize,
)
from jarvis.audio.stt import MockSTT
from jarvis.audio.vad import PRE_ROLL_S, UtteranceSegmenter
from jarvis.brain.mock import DemoLLM, MockLLM, make_reply
from jarvis.brain.provider import LLMError, RequestCancelled
from jarvis.brain.router import LLMRouter
from jarvis.controller import JarvisState
from jarvis.safety.approval import ApprovalRequest, CliApprovalProvider
from jarvis.safety.audit import AuditError, AuditLogger
from jarvis.safety.policy import Decision, SafetyPolicy
from tests.conftest import FakeApprover, FakeBackend, Rows
from tests.voice_fakes import EnergyVAD, FakeInput, FakeOutput, FakeTTS, load_wav, to_frames


class StubAsker:
    def __init__(self, answer: str | BaseException = "Hello.", during: float = 0) -> None:
        self.answer = answer
        self.during = during
        self.asked: list[str] = []
        self.complete = ""
        self.on_ask: Callable[[], None] = lambda: None

    def ask(self, text: str) -> str:
        self.asked.append(text)
        self.on_ask()
        time.sleep(self.during)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer

    def do(self, text: str, call: tuple[str, dict[str, object]]) -> str:
        return self.ask(text)

    def is_complete(self, text: str) -> bool:
        return text == self.complete


class Rig:
    """A voice loop fed with a recording of "What time is it?"."""

    def __init__(
        self, *replies: str | BaseException, latency_path: Path | None = None, ack_delay: float = 60
    ) -> None:
        audio = load_wav("what_time_is_it.wav")
        self.start = time.perf_counter() - 10
        self.source = FakeInput(to_frames(audio, self.start))
        self.output = FakeOutput()
        self.tts = FakeTTS()
        self.stt = MockSTT(replies or ["What time is it?"])
        self.shown: list[str] = []
        self.states: list[JarvisState] = []
        self.loop = VoiceLoop(
            self.source,
            self.output,
            UtteranceSegmenter(EnergyVAD()),
            self.stt,
            self.tts,
            show=self.shown.append,
            on_state=self.states.append,
            latency_path=latency_path,
            ack_delay=ack_delay,
        )

    def hold(self, router: object, pressed: float = 0.4, released: float = 2.0) -> Turn:
        self.loop.press(self.start + pressed)
        self.loop.release(self.start + released)
        turn = self.loop._presses.get_nowait()
        self.loop.run_turn(turn, router)  # type: ignore[arg-type]
        return turn

    def said(self) -> list[str]:
        return [self.tts.spoken[int(clip.samples[0])] for clip in self.output.clips]

    def router(
        self,
        provider: DemoLLM | MockLLM,
        backend: FakeBackend,
        approver: FakeApprover | CliApprovalProvider,
        audit_path: Path,
    ) -> LLMRouter:
        registry = ActionRegistry(
            [
                get_time_spec(backend),
                open_app_spec(backend, AppList(backend, {"notepad": "n.exe"})),
            ],
            SafetyPolicy({"open_app": Decision.ASK}),
            AnnouncedApproval(self.loop, approver),
            AuditLogger(audit_path),
        )
        return LLMRouter(provider, registry, self.loop.cancelled)


def test_spoken_question_is_answered_through_the_registry(
    backend: FakeBackend, audit_path: Path, audit_rows: Rows
) -> None:
    rig = Rig()
    rig.hold(rig.router(DemoLLM(), backend, FakeApprover(), audit_path))
    assert rig.shown == ["You: What time is it?", "Jarvis: Wednesday 23 December 2026, 14:05"]
    assert rig.said() == ["Wednesday 23 December 2026, 14:05"]
    assert [(r["tool"], r["event"]) for r in audit_rows()] == [
        ("get_time", "intent"),
        ("get_time", "ok"),
    ]
    assert audit_rows()[0]["transcript"] == "What time is it?"
    assert rig.states == ["listening", "transcribing", "thinking", "speaking", "idle"]


def test_speech_recognition_gets_the_whole_utterance() -> None:
    rig = Rig()
    rig.hold(StubAsker(), pressed=0.55)  # Pressed just after the first word began.
    (heard,) = rig.stt.heard
    audio = load_wav("what_time_is_it.wav")
    first_loud = next(i for i, value in enumerate(audio) if abs(int(value)) > 500)
    assert audio[first_loud : first_loud + 16_000].tobytes() in heard.tobytes()


@pytest.mark.parametrize("text", ["Stop.", "Never mind", "Jarvis, cancel!", "QUIET"])
def test_stop_phrases_never_reach_the_model(text: str) -> None:
    rig = Rig(text)
    router = StubAsker()
    rig.hold(router)
    assert router.asked == [] and rig.said() == []


@pytest.mark.parametrize("text", ["Stop the music", "Cancel my meeting", "Jarvis", ""])
def test_longer_requests_are_not_stop_phrases(text: str) -> None:
    assert not is_stop_phrase(text)


def test_nothing_is_asked_without_speech_or_words() -> None:
    silent = Rig()
    router = StubAsker()
    silent.hold(router, pressed=0.0, released=0.2)
    wordless = Rig("")
    wordless.hold(router)
    assert router.asked == []
    assert silent.shown == ["I did not hear any speech."] and silent.stt.heard == []
    assert wordless.shown == ["I did not catch that."]


def test_a_new_press_while_speaking_silences_the_rest() -> None:
    rig = Rig()
    rig.output.on_drain = lambda: rig.loop.press(time.perf_counter())
    turn = rig.hold(StubAsker("One. Two."))
    assert rig.said() == ["One.", "Two."]
    assert all(clip.cancelled.is_set() for clip in rig.output.clips) and turn.cancelled.is_set()
    assert not rig.loop._presses.get_nowait().cancelled.is_set()


def test_escape_between_sentences_stops_synthesis() -> None:
    rig = Rig()
    rig.tts.on_sentence = lambda: rig.loop.cancel() if len(rig.output.clips) == 1 else None
    rig.hold(StubAsker("One. Two. Three."))
    assert "Three." not in rig.tts.spoken


def test_cancel_during_listening_drops_the_recording() -> None:
    rig = Rig()
    rig.source.on_frame = lambda _: rig.loop.cancel()
    router = StubAsker()
    rig.hold(router)
    assert rig.stt.heard == [] and router.asked == [] and rig.shown == []


def test_a_press_superseded_before_its_turn_is_skipped() -> None:
    rig = Rig()
    router = StubAsker()
    rig.loop.press(rig.start + 0.4)
    first = rig.loop._presses.get_nowait()
    rig.loop.press(rig.start + 0.5)
    rig.loop.run_turn(first, router)
    assert router.asked == [] and rig.states == ["idle"]


def test_a_cancelled_answer_is_neither_shown_nor_spoken() -> None:
    rig = Rig()
    router = StubAsker("Too late.")
    router.on_ask = rig.loop.cancel
    rig.hold(router)
    assert rig.said() == [] and rig.shown == ["You: What time is it?"]


def test_cancelling_while_thinking_runs_no_tool(
    backend: FakeBackend, audit_path: Path, audit_rows: Rows
) -> None:
    rig = Rig("Open Notepad.")

    class CancelWhileAnswering(MockLLM):
        def complete(self, **kwargs):  # type: ignore[no-untyped-def]
            rig.loop.cancel()
            return super().complete(**kwargs)

    approver = FakeApprover(True)
    provider = CancelWhileAnswering([make_reply("", ("open_app", {"name": "notepad"}))])
    rig.hold(rig.router(provider, backend, approver, audit_path))
    assert backend.launched == [] and approver.requests == [] and audit_rows() == []


@pytest.mark.parametrize("words", ["yes", "Yes, approve it.", "y"])
def test_voice_never_approves(
    monkeypatch: pytest.MonkeyPatch, backend: FakeBackend, audit_path: Path, words: str
) -> None:
    """Speaking during an approval prompt needs the talk key, and that denies the request."""
    rig = Rig("Open Notepad.", words)

    def talk_over_the_prompt(_: str) -> str:
        rig.loop.press(rig.start + 0.4)
        rig.loop.release(rig.start + 2.0)
        return "" if rig.loop.cancelled() else "y"

    prompt = CliApprovalProvider(talk_over_the_prompt, lambda: True, lambda: None)
    replies = [make_reply("", ("open_app", {"name": "notepad"})), make_reply("Alright.")]
    router = rig.router(MockLLM(replies), backend, prompt, audit_path)
    rig.hold(router)
    rig.loop.run_turn(rig.loop._presses.get_nowait(), cast(Any, router))
    assert backend.launched == []
    assert rig.shown[-2:] == [f"You: {words}", "Jarvis: Alright."]


@pytest.mark.parametrize("approved", [True, False])
def test_approval_is_announced_and_decided_by_the_inner_provider(
    backend: FakeBackend, audit_path: Path, approved: bool
) -> None:
    rig = Rig("Open Notepad.")
    rig.hold(rig.router(DemoLLM(), backend, FakeApprover(approved), audit_path))
    assert rig.said()[0] == "Please check the screen to approve this."
    assert backend.launched == (["n.exe"] if approved else [])
    assert JarvisState.AWAITING_APPROVAL in rig.states


def test_waiting_for_approval_does_not_count_as_a_slow_answer(
    backend: FakeBackend, audit_path: Path
) -> None:
    rig = Rig("Open Notepad.")

    def think_it_over(_: str) -> str:
        time.sleep(0.3)
        return "y"

    prompt = CliApprovalProvider(think_it_over, lambda: True, lambda: None)
    rig.hold(rig.router(DemoLLM(), backend, prompt, audit_path))
    (timings,) = rig.loop.timings
    assert timings.approval >= 290
    assert timings.llm is not None and timings.llm < 250
    assert timings.first_audio is not None and timings.answer_audio is None


def test_a_cancelled_approval_still_logs_its_wait(backend: FakeBackend, audit_path: Path) -> None:
    rig = Rig("Open Notepad.")

    def give_up(_: str) -> str:
        time.sleep(0.1)
        rig.loop.cancel()
        return ""

    prompt = CliApprovalProvider(give_up, lambda: True, lambda: None)
    rig.hold(rig.router(DemoLLM(), backend, prompt, audit_path))
    assert rig.loop.timings[0].approval >= 90 and rig.loop.timings[0].llm is None


def test_approval_announcement_passes_on_only_the_inner_answer() -> None:
    request = ApprovalRequest(tool="t", description="d", tier=2, args_json="{}")  # type: ignore[arg-type]
    rig = Rig()
    assert AnnouncedApproval(rig.loop, FakeApprover("yes")).request(request) == "yes"  # type: ignore[comparison-overlap]
    with pytest.raises(OSError):
        AnnouncedApproval(rig.loop, FakeApprover(OSError())).request(request)


def test_slow_answers_are_acknowledged_first() -> None:
    rig = Rig(ack_delay=0.01)
    rig.hold(StubAsker("Done.", during=0.2))
    assert rig.said() == ["One moment.", "Done."]
    (timings,) = rig.loop.timings
    assert timings.first_audio is not None and timings.answer_audio is not None
    assert timings.first_audio < timings.answer_audio


def test_no_acknowledgement_after_a_fast_or_cancelled_answer() -> None:
    fast = Rig(ack_delay=0.05)
    fast.hold(StubAsker("Done."))
    cancelled = Rig(ack_delay=0.05)
    router = StubAsker(RequestCancelled())
    cancelled.hold(router)
    time.sleep(0.15)
    assert fast.said() == ["Done."] and cancelled.said() == []


def test_model_errors_are_spoken_and_the_loop_goes_on() -> None:
    rig = Rig("First", "Second")
    rig.hold(StubAsker(LLMError("Could not reach the API.")))
    rig.hold(StubAsker("Better."))
    assert rig.said() == ["Could not reach the API.", "Better."]


def test_speech_model_failures_do_not_end_the_loop() -> None:
    rig = Rig(SpeechError("Speech recognition failed."), "Hi")
    rig.hold(StubAsker())

    def fail() -> None:
        raise SpeechError("Speech synthesis failed.")

    rig.tts.on_sentence = fail
    rig.hold(StubAsker("The answer."))
    assert rig.shown == [
        "Speech recognition failed.",
        "You: Hi",
        "Jarvis: The answer.",
        "Speech synthesis failed.",
    ]


def test_an_unwritable_audit_log_ends_the_loop() -> None:
    with pytest.raises(AuditError):
        Rig().hold(StubAsker(AuditError("disk full")))


def test_own_voice_is_kept_out_of_the_recording() -> None:
    audio = load_wav("what_time_is_it.wav")
    speaking, quiet = Rig(), Rig()
    speaking.output.last_audible = speaking.start + 0.8
    for rig in (speaking, quiet):
        rig.hold(StubAsker())
    echo = audio[12_800:14_336]  # 0.80 to 0.896 s: the room echo, before the 0.1 s margin ends.
    after = audio[14_848:22_000]
    assert abs(echo).max() > 500
    assert echo.tobytes() in quiet.stt.heard[0].tobytes()
    assert speaking.stt.heard[0].tobytes().startswith(audio[14_848:15_360].tobytes())
    assert echo[-512:].tobytes() not in speaking.stt.heard[0].tobytes()
    assert after.tobytes() in speaking.stt.heard[0].tobytes()


def test_timings_are_logged_without_the_transcript(tmp_path: Path) -> None:
    path = tmp_path / "new" / "latency.jsonl"
    rig = Rig("a private question", latency_path=path)
    rig.hold(StubAsker("a private answer"))
    (line,) = path.read_text("ascii").splitlines()
    row = json.loads(line)
    assert "private" not in line
    assert set(row) == {"ts", *TurnTimings.model_fields} and None not in row.values()
    # Speech in the fixture ends 0.4 s before the key is released at 2.0 s.
    assert 250 < row["release_lag"] < 550


def test_an_unwritable_latency_log_does_not_stop_the_answer(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("")
    rig = Rig(latency_path=tmp_path / "file" / "latency.jsonl")
    rig.hold(StubAsker("Hello."))
    assert rig.said() == ["Hello."]


def test_summary_reports_medians() -> None:
    def timing(first: float | None, answer: float | None) -> TurnTimings:
        return TurnTimings(release_lag=0, endpoint=0, stt=0, first_audio=first, answer_audio=answer)

    rows = [timing(100, 100), timing(300, 900), timing(200, None)]
    assert summarize(rows) == "Median delay over 3 turns: first sound 200 ms, answer 500 ms."
    assert summarize([timing(None, None)]) == ""


def test_run_answers_presses_from_another_thread() -> None:
    rig = Rig()
    router = StubAsker(KeyboardInterrupt())

    def key_thread() -> None:
        rig.loop.press(rig.start + 0.4)
        rig.loop.release(rig.start + 2.0)

    threading.Timer(0.05, key_thread).start()
    with pytest.raises(KeyboardInterrupt):
        rig.loop.run(router)
    assert router.asked == ["What time is it?"]


def test_a_typed_request_is_answered_like_a_spoken_one(tmp_path: Path) -> None:
    latency = tmp_path / "latency.jsonl"
    rig = Rig(latency_path=latency)
    router = StubAsker("Hello.")
    rig.loop.submit("hi")
    rig.loop.run_turn(rig.loop._presses.get_nowait(), router)
    assert router.asked == ["hi"] and rig.said() == ["Hello."]
    assert rig.shown == ["You: hi", "Jarvis: Hello."] and rig.stt.heard == []
    assert rig.states == ["thinking", "speaking", "idle"]
    assert not latency.exists() and rig.loop.timings == []


def test_a_typed_request_replaces_the_one_before_it() -> None:
    rig = Rig()
    rig.loop.submit("first")
    rig.loop.submit("second")
    first, second = rig.loop._presses.get_nowait(), rig.loop._presses.get_nowait()
    assert first.cancelled.is_set() and not second.cancelled.is_set()


def test_a_typed_stop_never_reaches_the_model() -> None:
    rig = Rig()
    router = StubAsker()
    rig.loop.submit("stop")
    rig.loop.run_turn(rig.loop._presses.get_nowait(), router)
    assert router.asked == []


def test_close_cancels_the_answer_and_ends_the_loop() -> None:
    rig = Rig()
    router = StubAsker("Too late.")
    router.on_ask = rig.loop.close
    rig.loop.submit("hi")
    rig.loop.run(router)
    rig.loop.submit("after closing")
    assert rig.said() == [] and rig.loop._presses.empty()


def test_clip_starts_unplayed() -> None:
    assert Clip(load_wav("stop.wav"), threading.Event()).started is None


def test_an_announcement_is_spoken_without_a_request() -> None:
    rig = Rig()
    rig.loop.announce("Time's up.")
    assert rig.loop._announce_next() and not rig.loop._announce_next()
    assert rig.tts.spoken[-1] == "Time's up."
    assert rig.states == ["speaking", "idle"] and rig.shown == ["Jarvis: Time's up."]


def test_an_alarm_rings_until_it_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("jarvis.audio.loop._RING_GAP_S", 0.0)
    rig = Rig()

    def stop_the_third() -> None:
        if rig.tts.spoken.count("It is 07:00.") == 3:
            rig.loop.cancel()

    rig.output.on_drain = stop_the_third
    rig.loop.announce("It is 07:00.", rings=8)
    rig.loop._announce_next()
    assert rig.tts.spoken.count("It is 07:00.") == 3 and rig.states[-1] == "idle"


def test_a_request_goes_before_an_announcement() -> None:
    rig = Rig()
    rig.loop.announce("Time's up.")
    rig.loop.submit("hi")
    assert not rig.loop._announce_next()
    rig.loop.run_turn(rig.loop._presses.get_nowait(), StubAsker("Hello."))
    assert rig.loop._announce_next() and rig.tts.spoken[-2:] == ["Hello.", "Time's up."]


def test_stop_ends_only_the_announcement_that_is_being_said() -> None:
    rig = Rig()
    rig.output.on_drain = rig.loop.cancel
    rig.loop.announce("It is 07:00.", rings=8)
    rig.loop.announce("Good morning.")
    assert rig.loop._announce_next() and rig.loop._announce_next()
    assert rig.tts.spoken[-2:] == ["It is 07:00.", "Good morning."]


@pytest.mark.parametrize("has_speech", [True, False])
def test_an_announcement_waits_until_a_sentence_is_over(has_speech: bool) -> None:
    rig = Rig()
    waiting = Turn(rig.start, hands_free=True)
    frames = rig.loop._listen(waiting)
    next(frames)
    rig.loop._segmenter.has_speech = has_speech
    rig.loop.announce("Time's up.")
    assert (next(frames, None) is not None) is has_speech
    assert not waiting.cancelled.is_set()


def test_an_alarm_survives_one_broken_speaker() -> None:
    def fail() -> None:
        raise AudioDeviceError("The speaker stopped.")

    rig = Rig()
    rig.output.on_drain = fail
    rig.loop.announce("It is 07:00.", rings=8)
    for left in (1, 0):
        with pytest.raises(AudioDeviceError):
            rig.loop._announce_next()
        unsaid = rig.loop.take_unsaid()
        assert len(unsaid) == left
        rig = Rig()
        rig.output.on_drain = fail
        rig.loop.say_again(unsaid)
        if not left:
            assert not rig.loop._announce_next()


def test_a_gesture_listens_to_one_sentence() -> None:
    rig = Rig()
    rig.loop.listen_once()
    turn = rig.loop._presses.get_nowait()
    turn.pressed, turn.until = rig.start + 0.4, rig.start + 6
    asker = StubAsker("Fine.")
    rig.loop.run_turn(turn, asker)
    assert "You: What time is it?" in rig.shown
    assert rig.states[0] == "listening" and rig.states[-1] == "idle"


def test_a_gesture_gives_up_when_nobody_talks() -> None:
    rig = Rig()
    rig.loop._source = FakeInput(to_frames(np.zeros(16_000 * 9, np.float32), rig.start))
    turn = Turn(rig.start, hands_free=True, until=rig.start + 6)
    heard = list(rig.loop._listen(turn))
    assert heard[-1].end <= rig.start + 6.01


def test_a_gesture_does_not_hear_what_jarvis_was_saying() -> None:
    rig = Rig()
    rig.output.last_audible = rig.start + 1.1
    turn = Turn(rig.start + 1, hands_free=True, until=rig.start + 6)
    rig.loop.run_turn(turn, StubAsker("Fine."))
    assert turn.pressed - PRE_ROLL_S >= rig.start + 1.1


def test_a_reminder_waits_for_a_gesture_that_listens() -> None:
    rig = Rig()
    turn = Turn(rig.start, hands_free=True, until=rig.start + 6)
    rig.loop.announce("Time's up.")
    assert next(rig.loop._listen(turn), None) is not None


@pytest.mark.parametrize("ends", ["call", "rest"])
def test_a_call_or_microphone_test_ends_listening_by_gesture(ends: str) -> None:
    rig = Rig()
    rig.loop.listen_once()
    turn = rig.loop._presses.get_nowait()
    if ends == "call":
        rig.loop.start_call(muted=True)
    else:
        rig.loop.rest(True)
    assert turn.cancelled.is_set()
