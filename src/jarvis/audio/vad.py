"""Voice activity detection and cutting a stream into one utterance."""

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from jarvis.audio.interfaces import (
    FRAME_S,
    FRAME_SAMPLES,
    SAMPLE_RATE,
    VAD,
    Frame,
    Samples,
    SpeechError,
    to_float,
)
from jarvis.audio.models import SILERO_FILE, require

PRE_ROLL_S = 0.3
MIN_SPEECH_S = 0.25
MIN_SILENCE_S = 0.6
# After this silence, a request that is already complete is not waited out.
EARLY_SILENCE_S = 0.3
MAX_UTTERANCE_S = 15.0
_TAIL_S = 0.2
_RELEASE_GRACE_S = 0.3
_START_THRESHOLD = 0.5
_STAY_THRESHOLD = 0.35
_CONTEXT = 64


def _frames(seconds: float) -> int:
    return round(seconds / FRAME_S)


class SileroVAD:
    def __init__(self, models_dir: Path) -> None:
        require(models_dir, SILERO_FILE)
        try:
            import onnxruntime

            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = 1
            self._session = onnxruntime.InferenceSession(
                str(models_dir / SILERO_FILE), options, providers=["CPUExecutionProvider"]
            )
        except Exception as exc:
            raise SpeechError(f"Could not load the voice detector: {exc}") from exc
        self._rate = np.array(SAMPLE_RATE, dtype=np.int64)
        self.reset()

    def reset(self) -> None:
        self._state: NDArray[np.float32] = np.zeros((2, 1, 128), dtype=np.float32)
        self._context: NDArray[np.float32] = np.zeros(_CONTEXT, dtype=np.float32)

    def probability(self, samples: Samples) -> float:
        if len(samples) != FRAME_SAMPLES:
            raise ValueError(f"expected {FRAME_SAMPLES} samples, got {len(samples)}")
        audio = np.concatenate((self._context, to_float(samples)))
        inputs = {"input": audio[None], "state": self._state, "sr": self._rate}
        try:
            output, self._state = self._session.run(["output", "stateN"], inputs)
        except Exception as exc:
            raise SpeechError(f"Voice detection failed: {type(exc).__name__}") from exc
        self._context = audio[-_CONTEXT:]
        return float(output[0, 0])


@dataclass(frozen=True, slots=True)
class Utterance:
    samples: Samples
    speech_start: float
    speech_end: float
    # The time limit ended it, not a silence.
    cut: bool = False


class UtteranceSegmenter:
    def __init__(self, vad: VAD, clock: Callable[[], float] = time.perf_counter) -> None:
        self._vad = vad
        self._clock = clock
        # Whether someone has started to talk. Another thread may read it.
        self.has_speech = False

    def segment(
        self,
        frames: Iterable[Frame],
        released: Callable[[], float | None] | None = None,
        is_complete: Callable[[Samples], bool] = lambda _: False,
        goes_on: Callable[[Samples], bool] = lambda _: False,
    ) -> Utterance | None:
        """Return the speech in `frames`, or None if there was too little of it.

        With `released`, the talk key decides when the utterance ends, so the user may pause.
        Without it, a silence ends the utterance, or a shorter one if `is_complete` agrees.
        At the time limit, `goes_on` can double it once.
        """
        self._vad.reset()
        self.has_speech = False
        kept: list[Frame] = []
        first: int | None = None
        last = 0
        spoken = 0
        speaking = False
        settled: float | None = None
        limit = MAX_UTTERANCE_S
        cut = False
        for frame in frames:
            kept.append(frame)
            probability = self._vad.probability(frame.samples)
            speaking = probability >= (_STAY_THRESHOLD if speaking else _START_THRESHOLD)
            if speaking:
                last = len(kept) - 1
                first = last if first is None else first
                spoken += 1
                settled = None

            self.has_speech = first is not None
            if first is None:
                del kept[: -_frames(PRE_ROLL_S)]

            if released is not None:
                key_up = released()
                if key_up is not None and frame.end >= key_up + speaking * _RELEASE_GRACE_S:
                    break
            elif first is not None and len(kept) - 1 - last == _frames(EARLY_SILENCE_S):
                if spoken >= _frames(MIN_SPEECH_S) and is_complete(_join(kept, first, last)):
                    # What was said during the check is still waiting to be read.
                    settled = self._clock()
            elif settled is not None and frame.end >= settled:
                break
            elif first is not None and len(kept) - 1 - last >= _frames(MIN_SILENCE_S):
                if spoken >= _frames(MIN_SPEECH_S):
                    break
                del kept[: -_frames(PRE_ROLL_S)]
                first, spoken = None, 0
            if len(kept) >= _frames(PRE_ROLL_S + limit):
                is_first = limit == MAX_UTTERANCE_S and first is not None
                if is_first and goes_on(_join(kept, first or 0, last)):
                    limit *= 2
                    continue
                cut = True
                break

        if first is None or spoken < _frames(MIN_SPEECH_S):
            return None
        return Utterance(_join(kept, first, last), kept[first].end - FRAME_S, kept[last].end, cut)


def _join(kept: list[Frame], first: int, last: int) -> Samples:
    speech = kept[max(0, first - _frames(PRE_ROLL_S)) : last + 1 + _frames(_TAIL_S)]
    return np.concatenate([frame.samples for frame in speech])
