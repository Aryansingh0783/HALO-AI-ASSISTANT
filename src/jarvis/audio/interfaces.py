"""Shared audio types and the interfaces that tests fake."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from threading import Event
from typing import Final, NamedTuple, Protocol

import numpy as np
from numpy.typing import NDArray

SAMPLE_RATE: Final = 16_000
FRAME_SAMPLES = 512
FRAME_S = FRAME_SAMPLES / SAMPLE_RATE

Samples = NDArray[np.int16]


def to_float(samples: Samples) -> NDArray[np.float32]:
    return np.divide(samples, 32768, dtype=np.float32)


class SpeechError(RuntimeError):
    """A speech model is missing or failed. The message is safe to show to the user."""


class Frame(NamedTuple):
    """One block of microphone audio. `end` is when its last sample was captured."""

    end: float
    samples: Samples


@dataclass(slots=True)
class Clip:
    """Queued speech. Setting `cancelled` silences it, wherever it is in the queue."""

    samples: Samples
    cancelled: Event
    position: int = 0
    started: float | None = field(default=None)


class AudioInput(Protocol):
    def stream(self, since: float) -> Iterator[Frame]:
        """Yield every buffered and new frame that ends after `since`."""


class AudioOutput(Protocol):
    @property
    def last_audible(self) -> float:
        """When the most recent sample leaves the speaker."""

    def write(self, clip: Clip) -> None:
        """Queue a clip without waiting for it."""

    def drain(self, cancelled: Event) -> None:
        """Wait until everything has been heard or `cancelled` is set."""


class VAD(Protocol):
    def reset(self) -> None: ...

    def probability(self, samples: Samples) -> float:
        """Return how likely one frame is to contain speech."""


class STT(Protocol):
    def transcribe(self, samples: Samples) -> str:
        """Return the text of a 16 kHz recording, or raise SpeechError."""


class TTS(Protocol):
    sample_rate: int

    def synthesize(self, text: str) -> Iterator[Samples]:
        """Yield audio one sentence at a time, or raise SpeechError."""
