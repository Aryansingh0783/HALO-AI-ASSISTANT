"""The voice: what is said, how it is cut, and what reaches the model."""

import importlib
import json
import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from halo import preferences
from halo.audio import kokoro
from halo.audio.interfaces import SpeechError
from halo.audio.kokoro import RATE, KokoroTTS, _group, _to_kokoro, _write_out
from halo.audio.models import KOKORO_DIR
from halo.config import Settings
from halo.ui.app import _voice_tools

SIGNS = {sign: number for number, sign in enumerate(" .,!?ˈˌːdʌnhəlQwɜɪtæzIaeiouᵊbɒAk", start=1)}


class FakeSession:
    """A tone with silence around it, twice as loud as allowed if `peak` says so."""

    given: list[dict[str, Any]] = []
    peak = 0.5

    def __init__(self, *_: object, **__: object) -> None:
        FakeSession.given = []

    def run(self, _: object, given: dict[str, Any]) -> list[np.ndarray]:
        FakeSession.given.append(given)
        sound = np.zeros(RATE, np.float32)
        sound[RATE // 4 : RATE // 2] = self.peak
        return [sound[None]]


@pytest.fixture
def voice(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> KokoroTTS:
    folder = tmp_path / KOKORO_DIR
    folder.mkdir()
    (folder / "tokenizer.json").write_text(json.dumps({"model": {"vocab": SIGNS}}), "utf-8")
    np.repeat(np.arange(510, dtype=np.float32), 256).tofile(folder / "bm_lewis.bin")
    monkeypatch.setattr(kokoro, "require", lambda *_: None)
    options = lambda: SimpleNamespace(add_session_config_entry=lambda *_: None)  # noqa: E731
    library = SimpleNamespace(SessionOptions=options, InferenceSession=FakeSession)
    # Piper loads the real one when it is first imported.
    importlib.import_module("piper_tts.phonemize_espeak")
    monkeypatch.setitem(sys.modules, "onnxruntime", library)
    return KokoroTTS(tmp_path, "lewis", 1.2)


def test_the_silence_around_the_words_is_cut(voice: KokoroTTS) -> None:
    (samples,) = voice.synthesize("Done.")
    assert samples.dtype == np.int16 and len(samples) == round(0.46 * RATE)
    (given,) = FakeSession.given
    ids = given["input_ids"][0]
    assert ids[0] == ids[-1] == 0 and SIGNS["ʌ"] in ids
    assert given["style"].shape == (1, 256) and given["style"][0, 0] == len(ids) - 2
    assert given["speed"] == np.float32(1.2)


def test_the_speed_can_change_while_it_runs(voice: KokoroTTS) -> None:
    voice.speed = 0.8
    list(voice.synthesize("Done."))
    assert FakeSession.given[0]["speed"] == np.float32(0.8)


def test_a_loud_sound_does_not_crackle(voice: KokoroTTS, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeSession, "peak", 2.0)
    (samples,) = voice.synthesize("Done.")
    assert 30_000 < samples.max() < 32_000


def test_nothing_to_say_is_no_sound(voice: KokoroTTS) -> None:
    assert list(voice.synthesize("  ")) == [] == list(voice.synthesize("***"))


def test_a_broken_model_is_a_speech_error(
    voice: KokoroTTS, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr(FakeSession, "run", fail)
    with pytest.raises(SpeechError, match="RuntimeError"):
        list(voice.synthesize("Done."))


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("It is 14:05.", "It is 14 oh 5."),
        ("At 7:00, or 14:30", "At 7 o'clock, or 14:30"),
        ("At 7:00 PM, by 14:00", "At 7 PM, by 14 hundred"),
        ("It is 00:00.", "It is midnight."),
        ("It is set for 5:00 minutes.", "It is set for 5 minutes."),
        ("The track is 3:00 long.", "The track is 3:00 long."),
        ("1:00:00 left of 1:02:03, score 2:00", "1:00:00 left of 1:02:03, score 2:00"),
        ("It costs $5, plus tax.", "It costs 5 dollars, plus tax."),
        ("$5 million, $1.5M, €3bn", "5 million dollars, 1.5 million dollars, 3 billion euros"),
        ("$1, a $20 bill", "1 dollar, a 20 dollar bill"),
        ("a $3-a-month plan", "a 3 dollar a-month plan"),
        ("Apples, etc. We go.", "Apples, etc. We go."),
        ("Dr. Smith vs. Mrs. Lee", "doctor Smith versus missus Lee"),
        ("It cost $45.50, not £1,200.", "It cost 45.50 dollars, not 1,200 pounds."),
        ("Drive D: has 26 GB.", "Drive D: has 26 GB."),
    ],
)
def test_what_is_read_badly_is_written_out(text: str, said: str) -> None:
    assert _write_out(text) == said


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [
        ("tʃˈeə", "ʧˈɛː"),
        ("həlˈəʊ", "həlˈQ"),
        ("lˈɪtəl", "lˈɪtᵊl"),
        ("fˈɔːtɪ fˈaɪv", "fˈɔːti fˈIv"),
        ("ðeɪ", "ðA"),
        ("aɪ ˈəʊpənd", "ˌI ˈQpənd"),
        ("aɪm ɹˈaɪt", "ˌIm ɹˈIt"),
        ("hˈaɪʲ", "hˈI"),
    ],
)
def test_the_sounds_are_written_as_the_model_knows_them(theirs: str, ours: str) -> None:
    assert _to_kokoro(theirs) == ours


def test_short_sentences_are_joined_and_long_ones_cut() -> None:
    assert list(_group(["Hey!", "What's up?"])) == ["Hey! What's up?"]
    long = "word " * 30 + "end, " + "more " * 30
    parts = list(_group([long.strip(), "Bye."]))
    assert parts[0].endswith("end,") and parts[-1].endswith("Bye.")
    assert all(len(part) <= 180 for part in parts)
    assert " ".join(parts) == f"{long.strip()} Bye."
    first, *_, last = _group(["sure, " + "word " * 35 + "rest."])
    assert len(first) >= 25 and len(last) >= 25
    assert list(_group(["x" * 400])) == ["x" * 180, "x" * 180, "x" * 40]


def test_the_old_voice_is_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HALO_VOICE", "john")
    assert Settings().voice == "lewis"


def test_the_fixed_phrases_follow_the_speaking_speed(
    voice: KokoroTTS, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved: list[dict[str, object]] = []
    monkeypatch.setattr(preferences, "save", saved.append)
    monkeypatch.setattr(preferences, "fixed_by_environment", lambda: set())
    prepared = Event()
    loop: Any = SimpleNamespace(tts=voice, prepare_phrases=prepared.set)
    (spec,) = _voice_tools(loop)
    assert spec.handler(spec.params(change="slower")).ok
    assert voice.speed < 1.2 and saved == [{"voice_speed": voice.speed}]
    assert prepared.wait(5)
