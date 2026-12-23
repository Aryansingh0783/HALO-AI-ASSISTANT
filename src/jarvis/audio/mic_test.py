"""One recording that shows whether the microphone and speech recognition work."""

import time
from collections.abc import Callable
from itertools import takewhile
from typing import TYPE_CHECKING

import numpy as np
from pydantic import BaseModel

from jarvis.audio.devices import devices_in_use
from jarvis.audio.interfaces import Frame

if TYPE_CHECKING:
    from jarvis.config import Settings

TEST_S = 10


class MicTestResult(BaseModel):
    peak_percent: int
    # None if no speech was recognised.
    text: str | None

    def __str__(self) -> str:
        if self.text is not None:
            return f"Heard: {self.text or '(no words)'}"
        if self.peak_percent == 0:
            return (
                "The microphone sent only silence. Check that it is not muted, and that Windows "
                "privacy settings allow desktop apps to use it."
            )
        return "Sound arrived, but no speech was recognised in it."


def run_mic_test(
    settings: "Settings",
    *,
    on_ready: Callable[[], None],
    on_level: Callable[[int], None] = lambda _: None,
    cancelled: Callable[[], bool] = lambda: False,
) -> MicTestResult:
    """Listen for one sentence. Raises AudioDeviceError or SpeechError."""
    from jarvis.audio.capture import MicrophoneInput
    from jarvis.audio.stt import load_stt
    from jarvis.audio.vad import SileroVAD, UtteranceSegmenter

    peak = 0.0

    def measure(frame: Frame) -> bool:
        nonlocal peak
        level = 100 * int(np.abs(frame.samples.astype(np.int32)).max()) / 32768
        peak = max(peak, level)
        on_level(round(level))
        return frame.end < deadline and not cancelled()

    segmenter = UtteranceSegmenter(SileroVAD(settings.models_dir))
    stt = load_stt(settings.stt_engine, settings.models_dir, settings.hotwords)
    with devices_in_use(), MicrophoneInput(settings.input_device) as microphone:
        on_ready()
        start = time.perf_counter()
        deadline = start + TEST_S
        utterance = segmenter.segment(takewhile(measure, microphone.stream(start)))
    text = None if utterance is None or cancelled() else stt.transcribe(utterance.samples)
    # Rounded up, so that only true silence is 0.
    return MicTestResult(peak_percent=int(np.ceil(peak)), text=text)
