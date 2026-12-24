from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from jarvis.audio import vad
from jarvis.audio.interfaces import FRAME_S, Samples, SpeechError
from jarvis.audio.vad import SileroVAD, Utterance, UtteranceSegmenter
from tests.voice_fakes import EnergyVAD, load_wav, to_frames, tone


def _silence(seconds: float) -> Samples:
    return tone(seconds, level=0)


def _cut(*parts: Samples, released: float | None = None, hold: bool = False) -> Utterance | None:
    frames = to_frames(np.concatenate(parts))
    segmenter = UtteranceSegmenter(EnergyVAD())
    return segmenter.segment(frames, (lambda: released) if hold or released is not None else None)


def test_fixture_is_cut_out_with_its_pre_roll() -> None:
    utterance = _cut(load_wav("what_time_is_it.wav"))
    assert utterance is not None
    assert 1.2 < len(utterance.samples) / 16_000 < 1.9
    assert 1.4 < utterance.speech_end < 1.8


def test_silence_ends_an_utterance_without_a_key() -> None:
    utterance = _cut(_silence(1), tone(0.5), _silence(0.8), tone(0.5))
    assert utterance is not None
    assert utterance.speech_end == pytest.approx(1.5, abs=2 * FRAME_S)


def test_a_pause_while_the_key_is_held_does_not_end_the_utterance() -> None:
    utterance = _cut(tone(0.5), _silence(2), tone(0.5), _silence(0.5), released=3.2)
    assert utterance is not None
    assert utterance.speech_end == pytest.approx(3.0, abs=2 * FRAME_S)


def test_short_noise_is_not_speech() -> None:
    assert _cut(_silence(0.5), tone(0.1), _silence(1), released=1.0) is None
    assert _cut(_silence(0.5), tone(0.1), _silence(1)) is None


def test_short_noise_does_not_hide_later_speech() -> None:
    utterance = _cut(tone(0.1), _silence(1), tone(0.5), _silence(1))
    assert utterance is not None
    assert utterance.speech_end == pytest.approx(1.6, abs=3 * FRAME_S)


def test_a_word_cut_by_an_early_release_is_finished() -> None:
    utterance = _cut(tone(1.0), _silence(1), released=0.8)
    assert utterance is not None and utterance.speech_end == pytest.approx(1.0, abs=2 * FRAME_S)


def test_constant_noise_cannot_hold_the_microphone_open_after_release() -> None:
    utterance = _cut(tone(5), released=1.0)
    assert utterance is not None and utterance.speech_end == pytest.approx(1.3, abs=2 * FRAME_S)


@pytest.mark.parametrize("hold", [True, False])
def test_an_utterance_is_limited_to_fifteen_seconds(hold: bool) -> None:
    utterance = _cut(tone(30), hold=hold)
    assert utterance is not None and len(utterance.samples) / 16_000 == pytest.approx(15.3, abs=0.1)


def test_no_audio_is_no_speech() -> None:
    assert UtteranceSegmenter(EnergyVAD()).segment([]) is None


def test_the_detector_is_reset_for_every_utterance() -> None:
    vad = EnergyVAD()
    segmenter = UtteranceSegmenter(vad)
    segmenter.segment([])
    segmenter.segment([])
    assert vad.resets == 2


@pytest.mark.parametrize("wait", [14, 20])
def test_waiting_before_speaking_does_not_use_up_the_limit(wait: float) -> None:
    utterance = _cut(_silence(wait), tone(3), _silence(1), released=wait + 3.5)
    assert utterance is not None
    assert utterance.speech_end == pytest.approx(wait + 3, abs=2 * FRAME_S)


def test_a_failing_detector_is_a_speech_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fail(*_: object) -> None:
        raise RuntimeError("out of memory")

    monkeypatch.setattr(vad, "require", lambda *_: None)
    monkeypatch.setattr("onnxruntime.InferenceSession", lambda *_, **__: SimpleNamespace(run=fail))
    with pytest.raises(SpeechError, match="RuntimeError"):
        SileroVAD(tmp_path).probability(tone(FRAME_S))


def test_a_release_after_speech_ends_the_recording_at_once() -> None:
    frames = iter(to_frames(np.concatenate([tone(1), _silence(2)])))
    assert UtteranceSegmenter(EnergyVAD()).segment(frames, lambda: 1.5) is not None
    assert next(frames).end == pytest.approx(1.5, abs=3 * FRAME_S)


def test_a_complete_request_ends_after_a_shorter_silence() -> None:
    frames = to_frames(np.concatenate([tone(0.5), _silence(0.4), tone(0.5), _silence(1)]))
    heard: list[Samples] = []
    clock = [0.0]

    def cut(answers: list[bool]) -> tuple[Utterance | None, int]:
        left = iter(frames)

        def is_complete(samples: Samples) -> bool:
            heard.append(samples)
            return answers.pop(0)

        found = UtteranceSegmenter(EnergyVAD(), lambda: clock[0]).segment(
            left, is_complete=is_complete
        )
        return found, len(list(left))

    first, unread = cut([True])
    # The words that came during the check show that the request goes on.
    clock[0] = 1.0
    late, _ = cut([True, False])
    assert late is not None and late.speech_end == pytest.approx(1.4, abs=2 * FRAME_S)
    assert first is not None and first.speech_end == pytest.approx(0.5, abs=2 * FRAME_S)
    assert unread * FRAME_S > 1.5 and np.array_equal(first.samples, heard[0])
    # Asked once in each pause.
    second, _ = cut([False, False])
    assert second is not None and second.speech_end == pytest.approx(1.4, abs=2 * FRAME_S)
    assert len(heard) == 5
