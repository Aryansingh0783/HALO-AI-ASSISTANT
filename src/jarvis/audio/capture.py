"""Microphone capture into a short in-memory ring buffer."""

import time
from collections import deque
from collections.abc import Iterator
from threading import Condition
from typing import Any, Self

import numpy as np

from jarvis.audio.devices import AudioDeviceError, stream_options
from jarvis.audio.interfaces import FRAME_S, FRAME_SAMPLES, SAMPLE_RATE, Frame, Samples

_BUFFER_S = 5.0
_STALL_S = 2.0


class MicrophoneInput:
    """Keeps the last few seconds, so speech from just before the key press is not lost."""

    def __init__(self, device: int | str | None = None, backend: Any | None = None) -> None:
        self._device = device
        self._backend = backend
        self._stream: Any = None
        self._changed = Condition()
        self._frames: deque[tuple[int, Frame]] = deque(maxlen=round(_BUFFER_S / FRAME_S))
        self._count = 0

    def __enter__(self) -> Self:
        try:
            sd, options = stream_options(self._device, "input", self._backend)
            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                blocksize=FRAME_SAMPLES,
                channels=1,
                dtype="int16",
                latency="low",
                callback=self._on_audio,
                **options,
            )
            self._stream.start()
        except Exception as exc:
            self.__exit__()
            raise AudioDeviceError(f"Could not open the microphone: {exc}") from exc
        return self

    def __exit__(self, *_: object) -> None:
        if self._stream is not None:
            self._stream.close()
            self._stream = None

    def _on_audio(self, indata: Any, frames: int, time_info: Any, status: object) -> None:
        now = time.perf_counter()
        age = time_info.currentTime - time_info.inputBufferAdcTime - FRAME_S
        # Some drivers report no capture time.
        end = now - (age if 0 < age < 1 else self._stream.latency)
        frame = Frame(end, np.array(indata[:, 0], dtype=np.int16))
        with self._changed:
            self._frames.append((self._count, frame))
            self._count += 1
            self._changed.notify_all()

    def recent(self) -> Samples:
        with self._changed:
            frames = [frame.samples for _, frame in list(self._frames)[-2:]]
        return np.concatenate(frames) if frames else np.zeros(0, dtype=np.int16)

    def stream(self, since: float) -> Iterator[Frame]:
        position = 0
        while True:
            with self._changed:
                # The timeout also bounds how long Ctrl+C has to wait.
                if self._count == position:
                    self._changed.wait(_STALL_S)
                if self._count == position:
                    raise AudioDeviceError("The microphone stopped sending audio.")
                fresh = [frame for index, frame in self._frames if index >= position]
                position = self._count
            yield from (frame for frame in fresh if frame.end > since)
