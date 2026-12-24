"""The push-to-talk conversation loop."""

import json
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty, SimpleQueue
from statistics import median
from threading import Event, Lock, Timer
from typing import Literal
from uuid import uuid4

import numpy as np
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
from jarvis.audio.levels import Levels
from jarvis.audio.vad import PRE_ROLL_S, UtteranceSegmenter
from jarvis.brain.provider import LLMError, RequestCancelled
from jarvis.controller import Asker, JarvisState, Line, ToolCall
from jarvis.safety.approval import ApprovalProvider, ApprovalRequest

LineKind = Literal["request", "answer", "error", "notice", "end", "call_ended"]
STOP_PHRASES = frozenset({"stop", "cancel", "never mind", "nevermind", "quiet"})
# Room echo of Jarvis's own voice must not reach speech recognition.
_ECHO_S = 0.1
_ACK_DELAY_S = 0.8
_ACK_TEXT = "One moment."
_APPROVAL_TEXT = "Please check the screen to approve this."


@dataclass(eq=False, slots=True)
class Turn:
    """One hold of the talk key, one sentence of a call, or one typed request.

    The next one, or Escape, cancels everything it started.
    """

    pressed: float
    text: str | None = None
    id: str = field(default_factory=lambda: uuid4().hex)
    call: ToolCall | None = None
    # Heard without the talk key, during a call.
    hands_free: bool = False
    heard: bool = False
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
        on_line: Callable[[Line], None] = lambda _: None,
        levels: Callable[[], Levels] = Levels,
        latency_path: Path | None = None,
        ack_delay: float = _ACK_DELAY_S,
        phrases_later: bool = False,
    ) -> None:
        self._source = source
        self._output = output
        self._segmenter = segmenter
        self._stt = stt
        self._tts = tts
        self._show = show
        self._on_state = on_state
        self._on_line = on_line
        self.levels = levels
        self._in_call = False
        self._muted = False
        # Whether answers to typed requests are also spoken outside a call.
        self.speaks_typed = True
        self._latency_path = latency_path
        self._ack_delay = ack_delay
        self._presses: SimpleQueue[Turn] = SimpleQueue()
        self._latest: Turn | None = None
        self._turn: Turn | None = None
        self._latest_lock = Lock()
        self._closing = Event()
        self._ack_lock = Lock()
        # Empty means that nothing is said in their place.
        self._ack: list[Samples] = []
        self._approval: list[Samples] = []
        if not phrases_later:
            self.prepare_phrases()
        self.timings: list[TurnTimings] = []

    @property
    def tts(self) -> TTS:
        return self._tts

    def prepare_phrases(self) -> None:
        """Speak the fixed phrases ahead of time, so that they play at once."""
        self._ack = [clip for clip in self._tts.synthesize(_ACK_TEXT) if clip.size]
        self._approval = [clip for clip in self._tts.synthesize(_APPROVAL_TEXT) if clip.size]

    def press(self, at: float) -> None:
        self._start(Turn(at))

    def submit(self, text: str, request: str = "", call: ToolCall | None = None) -> None:
        """Answer a typed request, as if it had been spoken. `call` skips the model."""
        turn = Turn(time.perf_counter(), text, call=call)
        turn.id = request or turn.id
        self._start(turn)

    def start_call(self, *, muted: bool = False) -> None:
        """Listen without the talk key until `end_call`. A silence ends each sentence."""
        self._muted = muted
        self._in_call = True

    def end_call(self) -> None:
        self._in_call = False
        self.cancel()

    @property
    def in_call(self) -> bool:
        return self._in_call

    def mute(self, muted: bool) -> None:
        """Nothing said after muting is heard. What was said before is still answered."""
        self._muted = muted
        with self._latest_lock:
            turn = self._latest
            if muted and turn is not None and turn.hands_free and turn.released is None:
                turn.released = time.perf_counter()

    @property
    def request(self) -> str:
        """The request that is being answered."""
        return self._turn.id if self._turn is not None else ""

    def _next_in_call(self) -> Turn | None:
        with self._latest_lock:
            if not self._in_call or self._muted or not self._presses.empty():
                return None
            self._latest = Turn(time.perf_counter(), hands_free=True)
            return self._latest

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
                turn = self._presses.get(timeout=0.01 if self._in_call else 0.1)
            except Empty:
                waiting = self._next_in_call()
                if waiting is None:
                    continue
                turn = waiting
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
            self._say(turn, "error", str(exc))
            if turn.hands_free and not turn.heard:
                self._in_call = False
                self._say(turn, "call_ended", str(exc))
        finally:
            turn.ack_wanted = False
            self._on_state(JarvisState.IDLE)
            self._say(turn, "end")

    def _say(self, turn: Turn, kind: LineKind, text: str = "") -> None:
        self._on_line(Line(request=turn.id, kind=kind, text=text, spoken=turn.text is None))

    def _run_turn(self, turn: Turn, router: Asker) -> None:
        early: tuple[Samples, str] | None = None

        def is_complete(samples: Samples) -> bool:
            nonlocal early
            # A problem is reported once the user has finished.
            with suppress(SpeechError):
                early = samples, self._stt.transcribe(samples)
                return router.is_complete(early[1])
            return False

        if turn.hands_free:
            utterance = self._segmenter.segment(self._listen(turn), is_complete=is_complete)
        else:
            self._on_state(JarvisState.LISTENING)
            utterance = self._segmenter.segment(self._listen(turn), lambda: turn.released)
        heard = time.perf_counter()
        if turn.cancelled.is_set():
            return
        if utterance is None:
            if not turn.hands_free:
                self._notice(turn, "I did not hear any speech.")
            return

        turn.heard = True
        if turn.hands_free:
            self._on_state(JarvisState.LISTENING)
        self._on_state(JarvisState.TRANSCRIBING)
        if early is not None and np.array_equal(early[0], utterance.samples):
            text = early[1]
        else:
            text = self._stt.transcribe(utterance.samples)
        transcribed = time.perf_counter()
        if turn.cancelled.is_set():
            return
        if not text:
            if not turn.hands_free:
                self._notice(turn, "I did not catch that.")
            return
        self._show(f"You: {text}")
        self._say(turn, "request", text)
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

    def _notice(self, turn: Turn, text: str) -> None:
        self._show(text)
        self._say(turn, "notice", text)

    def _run_typed(self, turn: Turn, text: str, router: Asker) -> None:
        self._show(f"You: {text}")
        self._say(turn, "request", text)
        if not is_stop_phrase(text):
            now = time.perf_counter()
            # Not recorded, because the measured delays are those of speech.
            timings = TurnTimings(release_lag=0, endpoint=0, stt=0)
            self._answer(turn, router, text, timings, now, now)

    def _listen(self, turn: Turn) -> Iterator[Frame]:
        for frame in self._source.stream(turn.pressed - PRE_ROLL_S):
            if turn.cancelled.is_set():
                return
            if turn.hands_free and turn.released is not None and frame.end > turn.released:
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
        kind: LineKind = "answer"
        try:
            answer = router.do(text, turn.call) if turn.call else router.ask(text)
        except RequestCancelled:
            return
        except LLMError as exc:
            kind, answer = "error", str(exc)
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
        self._say(turn, kind, answer)
        if not self._speaks(turn):
            return
        self._on_state(JarvisState.SPEAKING)
        first: Clip | None = None
        try:
            for samples in self._tts.synthesize(answer):
                if turn.cancelled.is_set():
                    break
                if not samples.size:
                    continue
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

    def _speaks(self, turn: Turn) -> bool:
        return turn.text is None or self.speaks_typed or self._in_call

    def _write(self, turn: Turn, samples: Samples) -> Clip:
        clip = Clip(samples, turn.cancelled)
        turn.clips.append(clip)
        self._output.write(clip)
        return clip

    def _play_ack(self, turn: Turn) -> None:
        # Locked so that it can never be queued behind the answer it announces.
        with self._ack_lock:
            if turn.ack_wanted and self._speaks(turn):
                turn.ack_wanted = False
                for samples in self._ack:
                    self._write(turn, samples)

    def announce_approval(self) -> None:
        self._on_state(JarvisState.AWAITING_APPROVAL)
        turn = self._turn
        if turn is not None and self._speaks(turn):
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
