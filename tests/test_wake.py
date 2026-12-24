"""Talking to Halo by saying "Hey Halo"."""

import numpy as np
import pytest

from halo.audio.devices import AudioDeviceError
from halo.audio.interfaces import Frame, SpeechError
from halo.audio.loop import VoiceLoop
from halo.audio.stt import MockSTT
from halo.audio.vad import UtteranceSegmenter
from halo.audio.wake import after_wake_phrase, chime, is_closing, is_pc_audible
from halo.controller import Line
from tests.test_voice_loop import Rig, StubAsker
from tests.voice_fakes import EnergyVAD, to_frames


@pytest.mark.parametrize(
    ("text", "asked"),
    [
        ("Hey Halo, what time is it?", "what time is it?"),
        ("Hey, Halo.", ""),
        ("Okay, Halo plays some music.", "play some music."),
        ("I was watching a film, hey hello. Set the volume to 20.", "Set the volume to 20."),
        ("Halo is a computer in a film.", None),
        ("Okay, Hallow. Play some music.", "Play some music."),
        ("Hi, hello, how are you?", None),
        ("Say hello to Anna for me.", None),
        ("Hey, hollow walls are bad.", None),
        ("Hey Harlow, what time is it?", None),
        ("They Halo", None),
        ("A Halo, open Steam.", "open Steam."),
        ("We bought a Halo desk last week.", None),
        ("What time is it?", None),
        ("", None),
    ],
)
def test_the_wake_phrase(text: str, asked: str | None) -> None:
    assert after_wake_phrase(text) == asked


def test_phrases_that_end_a_conversation() -> None:
    assert all(map(is_closing, ("Go to sleep.", "Okay, that\u2019s all, Halo.", "Stop listening")))
    assert not any(map(is_closing, ("Put the PC to sleep", "Is that all?", "Stop", "")))


def test_the_chime_is_short_and_not_loud() -> None:
    for closing in (False, True):
        sound = chime(22_050, closing=closing)
        assert 0.1 < sound.size / 22_050 < 0.3 and 3000 < np.abs(sound).max() <= 5000


class Room:
    """A loop that waits for "Hey Halo", and hears one sentence at a time."""

    def __init__(self, *, on: bool = True) -> None:
        self.rig = Rig()
        self.lines: list[Line] = []
        self.asker = StubAsker()
        self.loop: VoiceLoop = self.rig.loop
        self.loop._on_line = self.lines.append
        self.loop._wake_word = on

    def hears(self, text: str) -> bool:
        self.loop._stt = MockSTT([text])
        turn = self.loop._next_hands_free()
        if turn is None:
            return False
        turn.pressed = self.rig.start + 0.4
        self.loop.run_turn(turn, self.asker)
        return True

    def kinds(self) -> list[str]:
        kinds: list[str] = [line.kind for line in self.lines]
        self.lines.clear()
        return kinds


def test_nothing_is_heard_while_it_is_off() -> None:
    assert not Room(on=False).hears("Hey Halo, what time is it?")


def test_a_request_after_the_wake_phrase_is_answered() -> None:
    room = Room()
    assert room.hears("Hey Halo, what time is it?")
    assert room.asker.asked == ["what time is it?"] and room.rig.said() == ["Hello."]
    assert room.kinds() == ["request", "answer", "end"]
    assert room.rig.states == ["listening", "transcribing", "thinking", "speaking", "idle"]


def test_other_speech_leaves_no_trace() -> None:
    room = Room()
    room.hears("My bank account is empty.")
    assert room.asker.asked == [] and room.lines == [] and room.rig.shown == []
    assert room.rig.states == [] and room.rig.output.clips == []
    # What was said meanwhile is still heard.
    turn = room.loop._next_hands_free()
    assert turn is not None and turn.pressed < room.rig.start + 5


def test_the_name_alone_is_answered_with_a_chime_and_waits() -> None:
    room = Room()
    room.hears("Hey Halo.")
    assert len(room.rig.output.clips) == 1 and room.kinds() == ["notice", "end"]
    room.hears("What time is it?")
    assert room.asker.asked == ["What time is it?"]


def test_more_can_be_said_for_a_moment_after_an_answer() -> None:
    room = Room()
    room.hears("Hey Halo, hello.")
    room.hears("And tomorrow?")
    assert room.asker.asked == ["hello.", "And tomorrow?"]
    room.loop._awake_until = room.rig.start
    room.hears("Not for Halo.")
    assert len(room.asker.asked) == 2


def test_a_conversation_does_not_go_on_forever_or_over_other_sound() -> None:
    room = Room()
    room.hears("Hey Halo, hello.")
    for _ in range(9):
        room.hears("A film is on.")
    assert len(room.asker.asked) == 6
    room.loop._is_pc_audible = lambda: True
    room.hears("Hey Halo, play a song.")
    room.hears("And I will always")
    assert room.asker.asked[-1] == "play a song."


@pytest.mark.parametrize("text", ["That's all.", "Stop.", "Go to sleep."])
def test_a_conversation_can_be_ended(text: str) -> None:
    room = Room()
    room.hears("Hey Halo, hello.")
    room.hears(text)
    room.hears("What time is it?")
    assert room.asker.asked == ["hello."]


def test_a_late_please_is_not_a_request() -> None:
    room = Room()
    room.hears("Hey Halo, hello.")
    room.hears("Please.")
    room.hears("And tomorrow?")
    assert room.asker.asked == ["hello.", "And tomorrow?"]


def test_stopping_also_ends_the_conversation() -> None:
    room = Room()
    room.hears("Hey Halo, hello.")
    room.loop.cancel()
    room.hears("What time is it?")
    assert room.asker.asked == ["hello."]


def test_go_to_sleep_ends_a_call() -> None:
    room = Room(on=False)
    room.loop.start_call()
    assert room.hears("Go to sleep.")
    assert not room.loop.in_call and room.kinds() == ["call_ended", "end"]


def test_a_call_takes_over() -> None:
    room = Room()
    waiting = room.loop._next_hands_free()
    assert waiting is not None and waiting.standby
    room.loop.start_call()
    assert waiting.cancelled.is_set()
    turn = room.loop._next_hands_free()
    assert turn is not None and not turn.standby
    room.loop.end_call()
    after = room.loop._next_hands_free()
    assert after is not None and after.standby


def test_a_problem_is_reported_once() -> None:
    room = Room()

    def fail(_: object) -> None:
        raise SpeechError("Speech recognition failed.")

    room.rig.source.on_frame = fail
    assert room.hears("Hey Halo") and not room.hears("Hey Halo")
    assert room.kinds() == ["error", "end"]


def test_a_microphone_without_sound_does_not_end_the_session() -> None:
    room = Room()

    def fail(_: object) -> None:
        raise AudioDeviceError("The microphone stopped sending audio.")

    room.rig.source.on_frame = fail
    assert room.hears("Hey Halo") and not room.hears("Hey Halo")
    assert room.loop.microphone_lost and room.kinds() == ["error", "end"]
    room.loop.submit("Hi")
    room.loop.run_turn(room.loop._presses.get_nowait(), room.asker)
    assert room.asker.asked == ["Hi"]


def test_a_stop_during_the_sound_check_is_kept() -> None:
    room = Room()

    def stop() -> bool:
        room.loop.cancel()
        return False

    room.loop._is_pc_audible = stop
    room.hears("Hey Halo, hello.")
    assert room.loop._awake_until == 0


def test_a_film_that_starts_after_the_answer_is_not_a_request() -> None:
    room = Room()
    room.hears("Hey Halo, hello.")
    room.loop._is_pc_audible = lambda: True
    room.hears("I will find you.")
    assert room.asker.asked == ["hello."]
    room.hears("Hey Halo.")
    room.hears("Next song.")
    assert room.asker.asked[-1] == "Next song."


def test_the_microphone_test_is_not_a_request() -> None:
    room = Room()
    waiting = room.loop._next_hands_free()
    room.loop.rest(True)
    assert waiting is not None and waiting.cancelled.is_set() and not room.hears("Hey Halo")
    room.loop.rest(False)
    assert room.hears("Hey Halo.")


def test_what_is_said_right_after_the_name_is_kept() -> None:
    room = Room()
    room.rig.output.last_audible = room.rig.start - 1
    room.hears("Hey Halo.")
    turn = room.loop._next_hands_free()
    assert turn is not None and turn.pressed < room.rig.start + 5
    # Also what was said while the chime was playing.
    room.loop._chime_end = room.rig.output.last_audible = turn.pressed + 1
    assert next(iter(room.loop._listen(turn))).end < turn.pressed + 0.1


def test_a_problem_with_the_sound_of_the_pc_is_harmless(monkeypatch: pytest.MonkeyPatch) -> None:
    from _ctypes import COMError

    from pycaw.utils import AudioUtilities

    def fail() -> None:
        raise COMError(-2147023728, "Element not found.", (None, None, None, 0, None))

    monkeypatch.setattr(AudioUtilities, "GetSpeakers", fail)
    assert is_pc_audible()


def _talk(seconds: float) -> list[Frame]:
    loud = np.tile(np.array([8000, -8000], dtype=np.int16), round(seconds * 8000))
    return to_frames(np.concatenate([loud, np.zeros(32_000, dtype=np.int16)]))


def test_talk_without_a_pause_is_cut_but_not_a_request() -> None:
    segmenter = UtteranceSegmenter(EnergyVAD())
    cut = segmenter.segment(_talk(20))
    assert cut is not None and cut.cut and 14 < cut.speech_end < 16
    whole = segmenter.segment(_talk(20), goes_on=lambda _: True)
    assert whole is not None and not whole.cut and 19.9 < whole.speech_end < 20.1
