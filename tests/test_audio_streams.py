"""Microphone and speaker streams, driven by calling their PortAudio callbacks directly."""

import time
from threading import Event, Timer
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import sounddevice

from jarvis.audio import capture, playback
from jarvis.audio.capture import MicrophoneInput
from jarvis.audio.devices import AudioDeviceError
from jarvis.audio.interfaces import FRAME_SAMPLES, Clip
from jarvis.audio.playback import SpeakerOutput


class FakeSoundDevice:
    def __init__(self, host_api: str = "MME", error: Exception | None = None) -> None:
        self.host_api = host_api
        self.error = error
        self.options: dict[str, Any] = {}
        self.closed = False
        self.latency = 0.05
        self.InputStream = self.OutputStream = self._open

    def _open(self, **options: Any) -> "FakeSoundDevice":
        self.options = options
        return self

    def start(self) -> None:
        if self.error:
            raise self.error

    def close(self) -> None:
        self.closed = True

    def query_devices(self, device: object, kind: str) -> dict[str, int]:
        return {"hostapi": 0}

    def query_hostapis(self, index: int) -> dict[str, str]:
        return {"name": self.host_api}

    def WasapiSettings(self, auto_convert: bool) -> str:  # noqa: N802
        return f"auto_convert={auto_convert}"


def _hear(mic: MicrophoneInput, value: int, age: float = 0.0) -> None:
    block = np.full((FRAME_SAMPLES, 1), value, dtype=np.int16)
    info = SimpleNamespace(currentTime=5.0 + age, inputBufferAdcTime=5.0)
    mic._on_audio(block, FRAME_SAMPLES, info, None)
    block.fill(-1)  # PortAudio reuses its buffer.


def _play(speaker: SpeakerOutput, frames: int = 4, delay: float = 0.0) -> list[int]:
    block = np.full((frames, 1), 99, dtype=np.int16)
    info = SimpleNamespace(currentTime=5.0, outputBufferDacTime=5.0 + delay)
    speaker._on_audio(block, frames, info, None)
    return [int(value) for value in block[:, 0]]


def _clip(*samples: int, cancelled: Event | None = None) -> Clip:
    return Clip(np.array(samples, dtype=np.int16), cancelled or Event())


def test_microphone_returns_audio_from_before_the_request() -> None:
    with MicrophoneInput(backend=FakeSoundDevice()) as mic:
        _hear(mic, 1)
        _hear(mic, 2)
        stream = mic.stream(time.perf_counter() - 0.3)
        assert [int(next(stream).samples[0]) for _ in range(2)] == [1, 2]
        _hear(mic, 3)
        assert int(next(stream).samples[0]) == 3
        assert next(mic.stream(0)).samples[0] == 1


def test_microphone_skips_audio_older_than_requested() -> None:
    with MicrophoneInput(backend=FakeSoundDevice()) as mic:
        _hear(mic, 1, age=0.532)
        _hear(mic, 2, age=0.032)
        assert next(mic.stream(time.perf_counter() - 0.3)).samples[0] == 2


def test_microphone_buffer_is_bounded() -> None:
    with MicrophoneInput(backend=FakeSoundDevice()) as mic:
        for value in range(400):
            _hear(mic, value)
        assert len(mic._frames) * FRAME_SAMPLES / 16_000 <= 5.01
        assert next(mic.stream(0)).samples[0] == 400 - len(mic._frames)


def test_silent_death_of_the_microphone_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(capture, "_STALL_S", 0.02)
    with (
        MicrophoneInput(backend=FakeSoundDevice()) as mic,
        pytest.raises(AudioDeviceError, match="stopped sending"),
    ):
        next(mic.stream(0))


@pytest.mark.parametrize(
    "make", [lambda sd: MicrophoneInput(7, sd), lambda sd: SpeakerOutput(22_050, 7, sd)]
)
def test_streams_open_in_the_speech_format(make: Any) -> None:
    mme, wasapi = FakeSoundDevice(), FakeSoundDevice("Windows WASAPI")
    with make(mme), make(wasapi):
        assert mme.options["device"] == 7 and "extra_settings" not in mme.options
        assert (mme.options["channels"], mme.options["dtype"]) == (1, "int16")
        assert mme.options["samplerate"] in {16_000, 22_050}
        assert wasapi.options["extra_settings"] == "auto_convert=True"
    assert mme.closed and wasapi.closed


@pytest.mark.parametrize(
    "make", [lambda sd: MicrophoneInput(backend=sd), lambda sd: SpeakerOutput(22_050, backend=sd)]
)
def test_a_device_that_cannot_open_is_reported_and_closed(make: Any) -> None:
    sd = FakeSoundDevice(error=OSError("in use"))
    with pytest.raises(AudioDeviceError, match="in use"):
        make(sd).__enter__()
    assert sd.closed


def test_clips_play_back_to_back_and_then_silence() -> None:
    with SpeakerOutput(22_050, backend=FakeSoundDevice()) as speaker:
        speaker.write(_clip(1, 2, 3))
        speaker.write(_clip())
        speaker.write(_clip(4, 5, 6))
        assert _play(speaker) == [1, 2, 3, 4]
        assert _play(speaker) == [5, 6, 0, 0]
        assert _play(speaker) == [0, 0, 0, 0]


def test_cancelling_silences_the_very_next_block() -> None:
    old, new = Event(), Event()
    with SpeakerOutput(22_050, backend=FakeSoundDevice()) as speaker:
        speaker.write(_clip(1, 1, 1, 1, 1, 1, 1, 1, cancelled=old))
        speaker.write(_clip(2, 2, cancelled=old))
        speaker.write(_clip(3, 3, cancelled=new))
        assert _play(speaker) == [1, 1, 1, 1]
        old.set()
        assert _play(speaker) == [3, 3, 0, 0]


@pytest.mark.parametrize(("delay", "expected"), [(0.09, 0.09), (0.0, 0.05)])
def test_start_time_includes_the_device_delay(delay: float, expected: float) -> None:
    clip = _clip(1, 2)
    with SpeakerOutput(22_050, backend=FakeSoundDevice()) as speaker:
        speaker.write(clip)
        before = time.perf_counter()
        _play(speaker, delay=delay)
    assert clip.started is not None and clip.started - before == pytest.approx(expected, abs=0.02)
    assert speaker.last_audible > clip.started


def test_drain_waits_for_the_last_sample_to_be_heard() -> None:
    with SpeakerOutput(22_050, backend=FakeSoundDevice()) as speaker:
        speaker.write(_clip(1))
        _play(speaker, delay=0.1)
        speaker.drain(Event())
        assert time.perf_counter() >= speaker.last_audible


def test_drain_ends_when_cancelled() -> None:
    cancelled = Event()
    with SpeakerOutput(22_050, backend=FakeSoundDevice()) as speaker:
        speaker.write(_clip(1, cancelled=cancelled))
        Timer(0.05, cancelled.set).start()
        speaker.drain(cancelled)


def test_silent_death_of_the_speaker_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(playback, "_STALL_S", 0.02)
    with SpeakerOutput(22_050, backend=FakeSoundDevice()) as speaker:
        speaker.write(_clip(1))
        with pytest.raises(AudioDeviceError, match="stopped accepting"):
            speaker.drain(Event())


class TwoMicrophones(FakeSoundDevice):
    """Matches names with the real sounddevice code, on a made-up list of devices."""

    def query_devices(self, device: object = None, kind: str | None = None) -> Any:
        names = ("Mic (Audio)", "Mic Array (Audio)")
        rows = [
            {"name": name, "index": 2 * api + i, "hostapi": api, "max_input_channels": 1}
            for api in range(2)
            for i, name in enumerate(names)
        ]
        if device is None:
            return rows
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(sounddevice, "query_devices", lambda *_: rows)
            patch.setattr(sounddevice, "query_hostapis", self.query_hostapis)
            return rows[sounddevice._get_device_id(device, kind, raise_on_error=True)]

    def query_hostapis(self, index: int | None = None) -> Any:
        apis = ({"name": "MME"}, {"name": "Windows WASAPI"})
        return apis if index is None else apis[index]


@pytest.mark.parametrize(
    ("name", "index"), [("Mic (Audio)", 2), ("Mic Array", 3), ("Mic (Audio), MME", 0), (1, 1)]
)
def test_a_device_can_be_chosen_by_name(name: str | int, index: int) -> None:
    sd = TwoMicrophones()
    with MicrophoneInput(name, sd):
        chosen = sd.options["device"]
        assert (
            chosen if isinstance(chosen, int) else sd.query_devices(chosen, "input")["index"]
        ) == index


def test_an_ambiguous_name_is_refused() -> None:
    with pytest.raises(AudioDeviceError, match="Multiple input devices"):
        MicrophoneInput("Mic", TwoMicrophones()).__enter__()
