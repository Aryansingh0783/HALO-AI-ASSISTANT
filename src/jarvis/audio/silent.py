"""Stand-ins for the microphone and the voice when they are off or missing."""

from collections.abc import Iterator
from threading import Event
from typing import Self

import numpy as np

from jarvis.audio.interfaces import Clip, Frame, Samples, SpeechError


class NoMicrophone:
    """Answers the talk key with the reason why Jarvis cannot listen."""

    def __init__(self, reason: str) -> None:
        self._reason = reason

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def recent(self) -> Samples:
        return np.zeros(0, dtype=np.int16)

    def stream(self, since: float) -> Iterator[Frame]:
        raise SpeechError(self._reason)

    def reset(self) -> None:
        pass

    def probability(self, samples: Samples) -> float:
        raise SpeechError(self._reason)

    def transcribe(self, samples: Samples) -> str:
        raise SpeechError(self._reason)


class NoVoice:
    """Is both the voice and the speaker."""

    sample_rate = 22_050
    last_audible = 0.0

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def recent(self) -> Samples:
        return np.zeros(0, dtype=np.int16)

    def synthesize(self, text: str) -> Iterator[Samples]:
        return iter(())

    def write(self, clip: Clip) -> None:
        pass

    def drain(self, cancelled: Event) -> None:
        pass
