import json
import time
from collections.abc import Callable
from threading import Event

import httpx2
import numpy as np
import pytest

from halo.audio import voicestudio
from halo.audio.interfaces import Samples, SpeechError
from halo.audio.voicestudio import VoiceStudioTTS, list_voices
from tests.voice_fakes import FakeTTS

URL = "http://127.0.0.1:3900/v1/"
SOUND = np.arange(30_000, dtype="<i2")


class Studio:
    """Answers like VoiceStudio. `fail` makes it act as if it were closed."""

    def __init__(self) -> None:
        self.asked: list[dict[str, object]] = []
        self.fail = False
        self.reply = httpx2.Response(200, headers={"content-type": "audio/pcm"})
        self.sound = SOUND.tobytes()

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == f"{URL}audio/speech"
        if self.fail:
            raise httpx2.ConnectError("refused")
        self.asked.append(json.loads(request.content))
        return httpx2.Response(
            self.reply.status_code, headers=self.reply.headers, content=self.sound
        )


@pytest.fixture
def studio() -> Studio:
    return Studio()


def _open(studio: Studio, backup: FakeTTS | None = None, **options: object) -> VoiceStudioTTS:
    transport = httpx2.MockTransport(studio)
    return VoiceStudioTTS(URL, backup=backup, transport=transport, **options)  # type: ignore[arg-type]


def _wait(done: Callable[[], object]) -> None:
    deadline = time.monotonic() + 5
    while not done() and time.monotonic() < deadline:
        time.sleep(0.005)
    assert done()


def _join(clips: list[Samples]) -> list[int]:
    return [int(value) for value in np.concatenate(clips)]


def _heard(tts: VoiceStudioTTS, text: str) -> list[Samples]:
    return [clip for clip in tts.synthesize(text) if clip.size]


def test_it_speaks_with_the_same_british_voice(studio: Studio) -> None:
    clips = list(_open(studio).synthesize("**Hello** there."))
    assert _join(clips) == SOUND.tolist() and all(clip.dtype == np.int16 for clip in clips)
    assert studio.asked == [
        {
            "model": "tts-1",
            "input": "Hello there.",
            "response_format": "pcm",
            "seed": 42,
            "speed": 1.0,
            "instruct": "male, middle-aged, low pitch, british accent",
        }
    ]


def test_a_voice_of_the_user_replaces_it(studio: Studio) -> None:
    list(_open(studio, voice="abc").synthesize("Hi."))
    assert studio.asked[0]["voice"] == "abc" and "instruct" not in studio.asked[0]


def test_a_long_text_is_split_after_a_sentence(studio: Studio) -> None:
    text = "This is one sentence. " * 400
    list(_open(studio).synthesize(text))
    parts = [str(body["input"]) for body in studio.asked]
    assert len(parts) == 3 and "".join(parts) == text.strip()
    assert all(len(part) <= 4000 and part.rstrip().endswith(".") for part in parts)


def test_nothing_is_asked_for_an_empty_text(studio: Studio) -> None:
    assert list(_open(studio).synthesize("**")) == [] and studio.asked == []


def test_the_other_voice_speaks_while_it_is_closed_and_says_so_once(
    studio: Studio, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[str] = []
    backup = FakeTTS()
    studio.fail = True
    tts = _open(studio, backup, tell=told.append)
    assert len(_heard(tts, "One. Two.")) == 2
    list(tts.synthesize("Three."))
    assert backup.spoken == ["One.", "Two.", "Three."]
    assert len(told) == 1 and told[0].endswith("Lewis speaks until then.")
    studio.fail = False
    monkeypatch.setattr(voicestudio, "_RETRY_S", 0)
    tts._retry_at = 0
    list(tts.synthesize("Four."))
    assert studio.asked[-1]["input"] == "Four." and len(backup.spoken) == 3


@pytest.mark.parametrize(
    ("status", "kind", "sound"),
    [(500, "audio/pcm", b"xx"), (200, "text/html", b"<html>"), (200, "audio/pcm", b"")],
)
def test_a_bad_answer_is_an_error_without_another_voice(
    studio: Studio, status: int, kind: str, sound: bytes
) -> None:
    studio.reply = httpx2.Response(status, headers={"content-type": kind})
    studio.sound = sound
    with pytest.raises(SpeechError, match="VoiceStudio"):
        list(_open(studio).synthesize("Hi."))


def test_a_redirect_is_not_followed(studio: Studio) -> None:
    headers = {"location": "https://example.com/", "content-type": "audio/pcm"}
    studio.reply = httpx2.Response(302, headers=headers)
    with pytest.raises(SpeechError):
        list(_open(studio).synthesize("Hi."))


def test_the_model_is_loaded_ahead_and_again_after_a_pause(
    studio: Studio, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready: list[bool] = []
    tts = _open(studio, FakeTTS())
    tts.wake(lambda: ready.append(True))
    _wait(lambda: ready)
    tts.wake(lambda: ready.append(True))
    assert len(studio.asked) == 1
    monkeypatch.setattr(voicestudio, "_COLD_AFTER_S", 0)
    tts.wake(lambda: ready.append(True))
    _wait(lambda: len(ready) == 2)
    assert len(studio.asked) == 2


def test_the_other_voice_prepares_the_fixed_phrases_only_once(studio: Studio) -> None:
    ready: list[bool] = []
    told: list[str] = []
    studio.fail = True
    tts = _open(studio, FakeTTS(), tell=told.append)
    for _ in range(3):
        tts.wake(lambda: ready.append(True))
        _wait(lambda: not tts._loading)
    _wait(lambda: ready)
    assert len(ready) == 1 and len(told) == 1


def test_a_closed_voice_stays_silent(studio: Studio) -> None:
    ready: list[bool] = []
    tts = _open(studio)
    tts.close()
    tts.wake(lambda: ready.append(True))
    with pytest.raises(SpeechError):
        list(tts.synthesize("Hi."))
    assert not ready and not studio.asked


def test_only_the_voices_of_the_user_are_listed() -> None:
    voices = [
        {"id": "alloy", "name": "Alloy", "type": "openai_alias"},
        {"id": "abc", "name": "Mine", "type": "profile"},
    ]

    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"voices": voices})

    assert list_voices(URL, httpx2.MockTransport(answer)) == {"abc": "Mine"}
    broken = httpx2.MockTransport(lambda _: httpx2.Response(200, text="?"))
    assert list_voices(URL, broken) == {}


def test_a_late_answer_can_be_given_up(studio: Studio) -> None:
    release = Event()

    def hang(request: httpx2.Request) -> httpx2.Response:
        release.wait(5)
        return studio(request)

    tts = VoiceStudioTTS(URL, transport=httpx2.MockTransport(hang))
    started = time.monotonic()
    try:
        waiting = tts.synthesize("Hi.")
        assert not next(waiting).size
        waiting.close()  # type: ignore[attr-defined]
        assert time.monotonic() - started < 2
    finally:
        release.set()


def test_the_model_is_loaded_again_after_a_failure(studio: Studio) -> None:
    backup = FakeTTS()
    ready: list[bool] = []
    tts = _open(studio, backup)
    list(tts.synthesize("One."))
    studio.fail = True
    list(tts.synthesize("Two."))
    studio.fail = False
    tts.wake(lambda: ready.append(True))
    _wait(lambda: ready)
    list(tts.synthesize("Three."))
    assert backup.spoken == ["Two."]
    assert [body["input"] for body in studio.asked] == ["One.", "Ready.", "Three."]


def test_a_short_answer_is_made_only_once(studio: Studio) -> None:
    tts = _open(studio)
    first, again = (_join(_heard(tts, "Opening Discord.")) for _ in range(2))
    assert first == again == SOUND.tolist() and len(studio.asked) == 1
    for _ in range(2):
        list(tts.synthesize("A longer answer. " * 10))
    assert len(studio.asked) == 3


def test_an_answer_that_was_cut_off_is_not_kept(studio: Studio) -> None:
    tts = _open(studio)
    waiting = tts.synthesize("Opening Discord.")
    while not next(waiting).size:
        pass
    waiting.close()  # type: ignore[attr-defined]
    assert _join(_heard(tts, "Opening Discord.")) == SOUND.tolist()


def test_the_model_is_kept_loaded_while_halo_is_used(
    studio: Studio, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voicestudio, "_REFRESH_S", 0.01)
    tts = _open(studio)
    tts.wake(lambda: None)
    _wait(lambda: len(studio.asked) >= 4)
    tts._keep_s = 0
    _wait(lambda: not tts._is_kept_warm)
    tts.close()


def test_a_new_speed_also_counts_for_answers_that_were_kept(studio: Studio) -> None:
    voice = _open(studio)
    list(voice.synthesize("Hi."))
    voice.speed = 0.9
    list(voice.synthesize("Hi."))
    assert [body["speed"] for body in studio.asked] == [1.0, 0.9]
