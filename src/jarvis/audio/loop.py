"""The push-to-talk conversation loop."""

import json
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty, SimpleQueue
from statistics import median
from threading import Event, Lock, Timer

from pydantic import BaseModel

from jarvis.audio.interfaces import (
    FRAME_S,
    STT,
    TTS,
    AudioInput,
    AudioOutput,
    Clip,
    Frame,
    Samples,
    SpeechError,
)
from jarvis.audio.vad import PRE_ROLL_S, UtteranceSegmenter
from jarvis.brain.provider import LLMError, RequestCancelled
from jarvis.controller import Asker, JarvisState
from jarvis.safety.approval import ApprovalProvider, ApprovalRequest

STOP_PHRASES = frozenset({"stop", "cancel", "never mind", "nevermind", "quiet"})
# Room echo of Jarvis's own voice must not reach speech recognition.
_ECHO_S = 0.1
_ACK_DELAY_S = 0.8
_ACK_TEXT = "One moment."
_APPROVAL_TEXT = "Please check the screen to approve this."


@dataclass(eq=False, slots=True)
class Turn:
    """One hold of the talk key, or one typed request.

    The next one, or Escape, cancels everything it started.
    """

    pressed: float
    text: str | None = None
    released: float | None = None
    cancelled: Event = field(default_factory=Event)
    ack_wanted: bool = True
    approval_wait: float = 0.0
    clips: list[Clip] = field(default_factory=list)


class TurnTimings(BaseModel):
    """Durations in milliseconds. `first_audio` and `answer_audio` count from the endpoint.

    `llm` excludes the wait for approval, and a turn with one has no `answer_audio`.
    """

    release_lag: float
    endpoint: float
    stt: float
    llm: float | None = None
    approval: float = 0
    tts_first_chunk: float | None = None
    playback_start: float | None = None
    first_audio: float | None = None
    answer_audio: float | None = None


def is_stop_phrase(text: str) -> bool:
    words = "".join(c if c.isalnum() else " " for c in text.casefold()).split()
    return " ".join(word for word in words if word not in {"jarvis", "hey", "please"}) in (
        STOP_PHRASES
    )


def summarize(timings: Sequence[TurnTimings]) -> str:
    parts = []
    for label, values in (
        ("first sound", [t.first_audio for t in timings if t.first_audio is not None]),
        ("answer", [t.answer_audio for t in timings if t.answer_audio is not None]),
    ):
        if values:
            parts.append(f"{label} {median(values):.0f} ms")
    return f"Median delay over {len(timings)} turns: {', '.join(parts)}." if parts else ""


class VoiceLoop:
    """Runs turns on the calling thread. Key events may arrive on any thread."""

    def __init__(
        self,
        source: AudioInput,
        output: AudioOutput,
        segmenter: UtteranceSegmenter,
        stt: STT,
        tts: TTS,
        *,
        show: Callable[[str], None],
        on_state: Callable[[JarvisState], None] = lambda _: None,
        latency_path: Path | None = None,
        ack_delay: float = _ACK_DELAY_S,
    ) -> None:
        self._source = source
        self._output = output
        self._segmenter = segmenter
        self._stt = stt
        self._tts = tts
        self._show = show
        self._on_state = on_state
        self._latency_path = latency_path
        self._ack_delay = ack_delay
        self._presses: SimpleQueue[Turn] = SimpleQueue()
        self._latest: Turn | None = None
        self._turn: Turn | None = None
        self._latest_lock = Lock()
        self._closing = Event()
        self._ack_lock = Lock()
        self._ack = list(tts.synthesize(_ACK_TEXT))
        self._approval = list(tts.synthesize(_APPROVAL_TEXT))
        self.timings: list[TurnTimings] = []

    def press(self, at: float) -> None:
        self._start(Turn(at))

    def submit(self, text: str) -> None:
        """Answer a typed request, as if it had been spoken."""
        self._start(Turn(time.perf_counter(), text))

    def _start(self, turn: Turn) -> None:
        # Locked, so that only the newest turn can ever be running without being cancelled.
        with self._latest_lock:
            self._cancel_latest()
            self._latest = turn
            if not self._closing.is_set():
                self._presses.put(turn)

    def release(self, at: float) -> None:
        if self._latest is not None:
            self._latest.released = at

    def cancel(self) -> None:
        with self._latest_lock:
            self._cancel_latest()

    def _cancel_latest(self) -> None:
        if self._latest is not None:
            self._latest.cancelled.set()

    def cancelled(self) -> bool:
        """Whether the request being answered was stopped."""
        return self._turn is not None and self._turn.cancelled.is_set()

    def close(self) -> None:
        """Cancel everything and make `run` return."""
        self._closing.set()
        self.cancel()

    def run(self, router: Asker) -> None:
        """Answer until Ctrl+C or `close`.

        Raises AudioDeviceError or AuditError if it cannot go on.
        """
        self._on_state(JarvisState.IDLE)
        while not self._closing.is_set():
            try:
                # Windows delivers Ctrl+C only between waits.
                turn = self._presses.get(timeout=0.1)
            except Empty:
                continue
            self.run_turn(turn, router)

    def run_turn(self, turn: Turn, router: Asker) -> None:
        self._turn = turn
        try:
            if turn.cancelled.is_set():
                return
            if turn.text is None:
                self._run_turn(turn, router)
            else:
                self._run_typed(turn, turn.text, router)
        except SpeechError as exc:
            self._show(str(exc))
        finally:
            turn.ack_wanted = False
            self._on_state(JarvisState.IDLE)

    def _run_turn(self, turn: Turn, router: Asker) -> None:
        self._on_state(JarvisState.LISTENING)
        utterance = self._segmenter.segment(self._listen(turn), lambda: turn.released)
        heard = time.perf_counter()
        if turn.cancelled.is_set():
            return
        if utterance is None:
            self._show("I did not hear any speech.")
            return

        self._on_state(JarvisState.TRANSCRIBING)
        text = self._stt.transcribe(utterance.samples)
        transcribed = time.perf_counter()
        if turn.cancelled.is_set():
            return
        if not text:
            self._show("I did not catch that.")
            return
        self._show(f"You: {text}")
        if is_stop_phrase(text):
            return

        # The user stops speaking at the endpoint, unless the time limit cut them off first.
        endpoint = min(turn.released or heard, heard)
        timings = TurnTimings(
            release_lag=_ms(utterance.speech_end, endpoint),
            endpoint=_ms(endpoint, heard),
            stt=_ms(heard, transcribed),
        )
        try:
            self._answer(turn, router, text, timings, transcribed, endpoint)
        finally:
            self._record(timings)

    def _run_typed(self, turn: Turn, text: str, router: Asker) -> None:
        self._show(f"You: {text}")
        if not is_stop_phrase(text):
            now = time.perf_counter()
            # Not recorded, because the measured delays are those of speech.
            timings = TurnTimings(release_lag=0, endpoint=0, stt=0)
            self._answer(turn, router, text, timings, now, now)

    def _listen(self, turn: Turn) -> Iterator[Frame]:
        for frame in self._source.stream(turn.pressed - PRE_ROLL_S):
            if turn.cancelled.is_set():
                return
            if frame.end - FRAME_S >= self._output.last_audible + _ECHO_S:
                yield frame

    def _answer(
        self,
        turn: Turn,
        router: Asker,
        text: str,
        timings: TurnTimings,
        transcribed: float,
        endpoint: float,
    ) -> None:
        self._on_state(JarvisState.THINKING)
        timer = Timer(self._ack_delay, self._play_ack, [turn])
        timer.daemon = True
        timer.start()
        try:
            answer = router.ask(text)
        except RequestCancelled:
            return
        except LLMError as exc:
            answer = str(exc)
        finally:
            timer.cancel()
            with self._ack_lock:
                turn.ack_wanted = False
            timings.approval = _ms(0, turn.approval_wait)
        answered = time.perf_counter()
        timings.llm = _ms(transcribed + turn.approval_wait, answered)
        if turn.cancelled.is_set():
            return

        self._show(f"Jarvis: {answer}")
        self._on_state(JarvisState.SPEAKING)
        first: Clip | None = None
        try:
            for samples in self._tts.synthesize(answer):
                if turn.cancelled.is_set():
                    break
                clip = self._write(turn, samples)
                if first is None:
                    first = clip
                    timings.tts_first_chunk = _ms(answered, time.perf_counter())
        except SpeechError as exc:
            self._show(str(exc))
        self._output.drain(turn.cancelled)
        if first is not None and first.started is not None:
            if not turn.approval_wait:
                timings.answer_audio = _ms(endpoint, first.started)
            timings.playback_start = _ms(answered, first.started)
        starts = [clip.started for clip in turn.clips if clip.started is not None]
        if starts:
            timings.first_audio = _ms(endpoint, min(starts))

    def _write(self, turn: Turn, samples: Samples) -> Clip:
        clip = Clip(samples, turn.cancelled)
        turn.clips.append(clip)
        self._output.write(clip)
        return clip

    def _play_ack(self, turn: Turn) -> None:
        # Locked so that it can never be queued behind the answer it announces.
        with self._ack_lock:
            if turn.ack_wanted:
                turn.ack_wanted = False
                for samples in self._ack:
                    self._write(turn, samples)

    def announce_approval(self) -> None:
        self._on_state(JarvisState.AWAITING_APPROVAL)
        turn = self._turn
        if turn is not None:
            with self._ack_lock:
                turn.ack_wanted = False
                for samples in self._approval:
                    self._write(turn, samples)

    def resume_thinking(self, waited: float) -> None:
        if self._turn is not None:
            self._turn.approval_wait += waited
        self._on_state(JarvisState.THINKING)

    def _record(self, timings: TurnTimings) -> None:
        self.timings.append(timings)
        if self._latency_path is None:
            return
        row = {"ts": datetime.now(UTC).isoformat(), **timings.model_dump()}
        try:
            self._latency_path.parent.mkdir(parents=True, exist_ok=True)
            with self._latency_path.open("a", encoding="ascii") as file:
                file.write(json.dumps(row) + "\n")
        except OSError as exc:
            print(f"Could not log the timings: {exc}", file=sys.stderr)


class AnnouncedApproval:
    """Says that approval is needed. The answer still comes only from `inner`, never from speech."""

    def __init__(self, loop: VoiceLoop, inner: ApprovalProvider) -> None:
        self._loop = loop
        self._inner = inner

    def request(self, request: ApprovalRequest) -> bool:
        self._loop.announce_approval()
        start = time.perf_counter()
        try:
            return self._inner.request(request)
        finally:
            self._loop.resume_thinking(time.perf_counter() - start)


def _ms(start: float, end: float) -> float:
    return round((end - start) * 1000, 1)
