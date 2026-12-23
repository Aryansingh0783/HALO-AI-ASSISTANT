"""Speech playback that can be cut off at any moment."""

import time
from collections import deque
from threading import Event, Lock
from typing import Any, Self

import numpy as np

from jarvis.audio.devices import AudioDeviceError, stream_options
from jarvis.audio.interfaces import Clip, Samples
from jarvis.audio.levels import WINDOW

_STALL_S = 2.0


class SpeakerOutput:
    def __init__(
        self, sample_rate: int, device: int | str | None = None, backend: Any | None = None
    ) -> None:
        self._sample_rate = sample_rate
        self._device = device
        self._backend = backend
        self._stream: Any = None
        self._lock = Lock()
        self._clips: deque[Clip] = deque()
        self._last_audible = 0.0
        self._last_callback = 0.0
        self._played: Samples = np.zeros(0, dtype=np.int16)

    @property
    def last_audible(self) -> float:
        return self._last_audible

    def __enter__(self) -> Self:
        try:
            sd, options = stream_options(self._device, "output", self._backend)
            self._stream = sd.OutputStream(
                samplerate=self._sample_rate,
                channels=1,
                dtype="int16",
                latency="low",
                callback=self._on_audio,
                **options,
            )
            self._last_callback = time.perf_counter()
            self._stream.start()
        except Exception as exc:
            self.__exit__()
            raise AudioDeviceError(f"Could not open the speaker: {exc}") from exc
        return self

    def __exit__(self, *_: object) -> None:
        if self._stream is not None:
            self._stream.close()
            self._stream = None

    def _on_audio(self, outdata: Any, frames: int, time_info: Any, status: object) -> None:
        now = time.perf_counter()
        delay = time_info.outputBufferDacTime - time_info.currentTime
        # Some drivers report no playback time.
        audible = now + (delay if 0 < delay < 1 else self._stream.latency)
        outdata.fill(0)
        filled = 0
        with self._lock:
            self._last_callback = now
            while filled < frames and self._clips:
                clip = self._clips[0]
                count = min(frames - filled, len(clip.samples) - clip.position)
                if clip.cancelled.is_set() or count == 0:
                    self._clips.popleft()
                    continue
                if clip.started is None:
                    clip.started = audible + filled / self._sample_rate
                end = clip.position + count
                outdata[filled : filled + count, 0] = clip.samples[clip.position : end]
                clip.position = end
                filled += count
            if filled:
                self._last_audible = audible + filled / self._sample_rate
            self._played = np.concatenate((self._played, outdata[:, 0]))[-WINDOW:]

    def recent(self) -> Samples:
        return self._played

    def write(self, clip: Clip) -> None:
        with self._lock:
            self._clips.append(clip)

    def drain(self, cancelled: Event) -> None:
        while not cancelled.is_set():
            now = time.perf_counter()
            with self._lock:
                done = not self._clips and now >= self._last_audible
                stalled = now - self._last_callback > _STALL_S
            if done:
                return
            if stalled:
                raise AudioDeviceError("The speaker stopped accepting audio.")
            cancelled.wait(0.01)
