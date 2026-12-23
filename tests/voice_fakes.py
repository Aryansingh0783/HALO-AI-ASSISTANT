"""Fakes for the microphone, speaker and speech models. Nothing here touches hardware."""

import time
import wave
from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Event
from typing import Self

import numpy as np

from jarvis.audio.devices import AudioDeviceError
from jarvis.audio.interfaces import FRAME_S, FRAME_SAMPLES, Clip, Frame, Samples

# Synthetic speech from the public domain Piper voice en_US-john, with silence around it.
FIXTURES = Path(__file__).parent / "fixtures"


def load_wav(name: str) -> Samples:
    with wave.open(str(FIXTURES / name)) as file:
        assert (file.getframerate(), file.getnchannels(), file.getsampwidth()) == (16_000, 1, 2)
        return np.frombuffer(file.readframes(file.getnframes()), dtype=np.int16)


def to_frames(samples: Samples, start: float = 0.0) -> list[Frame]:
    return [
        Frame(start + (i + 1) * FRAME_S, samples[i * FRAME_SAMPLES : (i + 1) * FRAME_SAMPLES])
        for i in range(len(samples) // FRAME_SAMPLES)
    ]


def tone(seconds: float, level: int = 8000) -> Samples:
    return np.full(round(seconds / FRAME_S) * FRAME_SAMPLES, level, dtype=np.int16)


class EnergyVAD:
    """Calls every loud frame speech, which is enough for clean fixtures."""

    def __init__(self) -> None:
        self.resets = 0

    def reset(self) -> None:
        self.resets += 1

    def probability(self, samples: Samples) -> float:
        return float(np.abs(samples.astype(np.int32)).max() > 500)


class FakeInput:
    def __init__(self, frames: list[Frame]) -> None:
        self.frames = frames
        self.on_frame: Callable[[Frame], None] = lambda _: None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def recent(self) -> Samples:
        return np.zeros(0, dtype=np.int16)

    def stream(self, since: float) -> Iterator[Frame]:
        for frame in self.frames:
            if frame.end > since:
                self.on_frame(frame)
                yield frame
        raise AudioDeviceError("The fake microphone ran out of audio.")


class FakeOutput:
    """Plays instantly. `on_drain` runs while speech would be audible."""

    def __init__(self) -> None:
        self.last_audible = 0.0
        self.clips: list[Clip] = []
        self.on_drain: Callable[[], None] = lambda: None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def recent(self) -> Samples:
        return np.zeros(0, dtype=np.int16)

    def write(self, clip: Clip) -> None:
        clip.started = time.perf_counter()
        self.clips.append(clip)

    def drain(self, cancelled: Event) -> None:
        self.on_drain()


class FakeTTS:
    """Returns one clip per sentence, holding the sentence's index in `spoken`."""

    sample_rate = 22_050

    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.on_sentence: Callable[[], None] = lambda: None

    def synthesize(self, text: str) -> Iterator[Samples]:
        for sentence in text.replace(". ", ".\n").splitlines():
            self.on_sentence()
            self.spoken.append(sentence)
            yield np.array([len(self.spoken) - 1], dtype=np.int16)
