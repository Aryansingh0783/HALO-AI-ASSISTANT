"""How loud and at which pitches the microphone and the voice sound, for the wave on the screen."""

from collections.abc import Callable
from typing import NamedTuple

import numpy as np

from jarvis.audio.interfaces import Samples, to_float

BANDS = 20
WINDOW = 1024
_LOW_HZ, _HIGH_HZ = 85, 3400
_MIN_DB, _MAX_DB = -84, -22
_SMOOTHING = 0.54
_GAIN = 10


class Level(NamedTuple):
    volume: float = 0.0
    bands: tuple[int, ...] = (0,) * BANDS


class Levels(NamedTuple):
    microphone: Level = Level()
    voice: Level = Level()


class Spectrum:
    """Matches the browser analyser that the original interface reads."""

    def __init__(self, sample_rate: int, recent: Callable[[], Samples]) -> None:
        self._recent = recent
        self._window = np.blackman(WINDOW)
        self._smooth = np.zeros(WINDOW // 2 + 1)
        steps = _LOW_HZ * (_HIGH_HZ / _LOW_HZ) ** (np.arange(BANDS + 1) / BANDS)
        bins = np.round(steps * WINDOW / sample_rate)
        self._edges = np.clip(bins, 1, WINDOW // 2 - 1).astype(int)

    def read(self) -> Level:
        sound = to_float(self._recent()[-WINDOW:])
        if len(sound) < WINDOW:
            sound = np.pad(sound, (WINDOW - len(sound), 0))
        volume = min(1.0, float(np.sqrt(np.mean(sound**2))) * _GAIN)
        strength = np.abs(np.fft.rfft(sound * self._window)) / WINDOW
        self._smooth = _SMOOTHING * self._smooth + (1 - _SMOOTHING) * strength
        decibels = 20 * np.log10(np.maximum(self._smooth, 1e-9))
        shown = np.clip((decibels - _MIN_DB) / (_MAX_DB - _MIN_DB) * 255, 0, 255)
        pairs = zip(self._edges, self._edges[1:], strict=False)
        return Level(volume, tuple(int(shown[a : max(a + 1, b)].max()) for a, b in pairs))
