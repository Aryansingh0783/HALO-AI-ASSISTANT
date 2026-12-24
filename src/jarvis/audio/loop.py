"""The push-to-talk conversation loop."""

import json
import sys
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty, SimpleQueue
from statistics import median
from threading import Event, Lock, Timer
from typing import Literal
from uuid import uuid4

import numpy as np
from pydantic import BaseModel

from jarvis.audio.devices import AudioDeviceError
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
from jarvis.audio.vad import PRE_ROLL_S, Utterance, UtteranceSegmenter
from jarvis.audio.wake import after_wake_phrase, chime, is_closing, is_courtesy
from jarvis.brain.provider import LLMError, RequestCancelled
from jarvis.controller import Asker, JarvisState, Line, ToolCall
from jarvis.safety.approval import ApprovalProvider, ApprovalRequest

LineKind = Literal["request", "answer", "error", "notice", "end", "call_ended"]
STOP_PHRASES = frozenset({"stop", "cancel", "never mind", "nevermind", "quiet"})
# Room echo of Jarvis's own voice must not reach speech recognition.
_ECHO_S = 0.1
_ACK_DELAY_S = 0.8
# How long something can be added after an answer without saying "Hey Jarvis" again.
_FOLLOW_UP_S = 6.0
# So that a television cannot keep a conversation going.
_MAX_FOLLOW_UPS = 5
# Heard again after a cut, so that "Hey Jarvis" is not split in two.
_OVERLAP_S = 1.5
# Between two rings of an alarm.
_RING_GAP_S = 2.0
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
    # Heard without the talk key, during a call or after "Hey Jarvis".
    hands_free: bool = False
    # Waits for "Hey Jarvis". Until then nobody learns of what is heard.
    standby: bool = False
    # Asked for without a key: chimes first, and ends at this time if nobody starts to talk.
    until: float | None = None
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


@dataclass(frozen=True, slots=True)
class Announcement:
    text: str
    rings: int = 1
    # Whether a speaker already failed while it was being said.
    failed: bool = False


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
        wake_word: bool = False,
        is_pc_audible: Callable[[], bool] = lambda: False,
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
        self._wake_word = wake_word
        self._is_pc_audible = is_pc_audible
        # Until then, what is said is meant for Jarvis.
        self._awake_until = 0.0
        self._follow_ups = 0
        self._resting = False
        # The microphone stopped sending while waiting for "Hey Jarvis".
        self.microphone_lost = False
        # Of the last chime, which is too soft and pure to be taken for speech.
        self._chime_end = 0.0
        # The end of what was heard last but not meant for Jarvis.
        self._heard_until: float | None = None
        # Whether answers to typed requests are also spoken outside a call.
        self.speaks_typed = True
        self._latency_path = latency_path
        self._ack_delay = ack_delay
        self._presses: SimpleQueue[Turn] = SimpleQueue()
        # What Jarvis says by itself.
        self._announcements: deque[Announcement] = deque()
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

    def listen_once(self) -> None:
        """Chime and hear one sentence, which a silence ends."""
        now = time.perf_counter()
        self._start(Turn(now, hands_free=True, until=now + _FOLLOW_UP_S))

    def submit(self, text: str, request: str = "", call: ToolCall | None = None) -> None:
        """Answer a typed request, as if it had been spoken. `call` skips the model."""
        turn = Turn(time.perf_counter(), text, call=call)
        turn.id = request or turn.id
        self._start(turn)

    def announce(self, text: str, *, rings: int = 1) -> None:
        """Say something that nobody asked for just now, after what is being said or done.

        `cancel` ends only the one that is being said, so that none is lost.
        """
        self._announcements.append(Announcement(text, rings))

    def take_unsaid(self) -> list[Announcement]:
        """Return what this loop can no longer say, for the next one."""
        unsaid = list(self._announcements)
        self._announcements.clear()
        return unsaid

    def say_again(self, unsaid: Iterable[Announcement]) -> None:
        self._announcements.extend(unsaid)

    def start_call(self, *, muted: bool = False) -> None:
        """Listen without the talk key until `end_call`. A silence ends each sentence."""
        self._muted = muted
        with self._latest_lock:
            self._in_call = True
            self._stop_waiting()

    def rest(self, resting: bool) -> None:
        """Do not listen for "Hey Jarvis" meanwhile."""
        with self._latest_lock:
            self._resting = resting
            self._awake_until = 0.0
            if resting:
                self._stop_waiting()

    def _stop_waiting(self) -> None:
        turn = self._latest
        if turn is not None and (turn.standby or turn.until is not None) and not turn.heard:
            turn.cancelled.set()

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
            is_listening = turn is not None and turn.hands_free and not turn.standby
            if muted and turn is not None and is_listening and turn.released is None:
                turn.released = time.perf_counter()

    @property
    def request(self) -> str:
        """The request that is being answered."""
        return self._turn.id if self._turn is not None else ""

    def _next_hands_free(self) -> Turn | None:
        with self._latest_lock:
            waits = self._wake_word and not self._resting
            is_on = not self._muted if self._in_call else waits
            if not is_on or self._announcements or not self._presses.empty():
                return None
            now, heard, self._heard_until = time.perf_counter(), self._heard_until, None
            standby = not self._in_call
            # Someone may have gone on talking while the last sentence was being recognised.
            start = heard + PRE_ROLL_S if standby and heard is not None else now
            self._latest = Turn(start, hands_free=True, standby=standby)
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
            self._awake_until = 0.0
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
                if self._announce_next():
                    continue
                waiting = self._next_hands_free()
                if waiting is None:
                    continue
                turn = waiting
            self.run_turn(turn, router)

    def _announce_next(self) -> bool:
        with self._latest_lock:
            if not self._announcements or not self._presses.empty():
                return False
            item = self._announcements.popleft()
            text = item.text
            # Newest, so that Stop, the talk key and a typed request end it.
            turn = self._latest = Turn(time.perf_counter(), text)
        self._turn = turn
        self._show(f"Jarvis: {text}")
        self._on_state(JarvisState.SPEAKING)
        try:
            for ring in range(item.rings):
                if ring and turn.cancelled.wait(_RING_GAP_S):
                    break
                for _ in range(2):
                    self._write(turn, chime(self._tts.sample_rate))
                for samples in self._tts.synthesize(text):
                    if turn.cancelled.is_set():
                        break
                    if samples.size:
                        self._write(turn, samples)
                self._output.drain(turn.cancelled)
        except SpeechError as exc:
            self._show(str(exc))
        except AudioDeviceError:
            # The next session may have a speaker that works. Only once, or it would never end.
            if not item.failed:
                self._announcements.appendleft(replace(item, failed=True))
            raise
        finally:
            self._on_state(JarvisState.IDLE)
        return True

    def run_turn(self, turn: Turn, router: Asker) -> None:
        self._turn = turn
        try:
            if turn.cancelled.is_set():
                return
            if turn.text is None:
                self._run_turn(turn, router)
            else:
                self._run_typed(turn, turn.text, router)
        except AudioDeviceError as exc:
            if not turn.standby or turn.heard:
                raise
            # Typed requests still work, and a new session would only fail the same way.
            self._wake_word, self.microphone_lost, turn.heard = False, True, True
            self._show(str(exc))
            self._say(turn, "error", str(exc))
        except SpeechError as exc:
            self._show(str(exc))
            self._say(turn, "error", str(exc))
            if turn.standby and not turn.heard:
                self._wake_word, turn.heard = False, True
            elif turn.hands_free and turn.until is None and not turn.heard:
                self._in_call = False
                self._say(turn, "call_ended", str(exc))
        finally:
            turn.ack_wanted = False
            if turn.heard or not turn.standby:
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
                asked = after_wake_phrase(early[1]) if turn.standby else early[1]
                return bool(asked) and router.is_complete(asked or "")
            return False

        def has_wake_phrase(samples: Samples) -> bool:
            # Others may have talked without a pause until then.
            return turn.standby and after_wake_phrase(self._stt.transcribe(samples)) is not None

        if turn.until is not None:
            self._on_state(JarvisState.LISTENING)
            # What Jarvis was just saying is not for it.
            quiet = self._output.last_audible + _ECHO_S + PRE_ROLL_S
            self._play_chime(turn)
            turn.pressed = max(turn.pressed, quiet)
        if turn.hands_free:
            utterance = self._segmenter.segment(
                self._listen(turn), is_complete=is_complete, goes_on=has_wake_phrase
            )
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

        if not turn.standby:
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
        if turn.standby:
            asked = self._meant_for_jarvis(turn, text, utterance)
            if asked is None:
                return
            text = asked
        if not text:
            if not turn.hands_free:
                self._notice(turn, "I did not catch that.")
            return
        if turn.hands_free and is_closing(text):
            self._close_conversation(turn)
            return
        self._show(f"You: {text}")
        self._say(turn, "request", text)
        if is_stop_phrase(text):
            self._awake_until = 0.0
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
        if turn.standby and not turn.cancelled.is_set():
            self._expect_more(turn)

    def _meant_for_jarvis(self, turn: Turn, text: str, utterance: Utterance) -> str | None:
        """Return the request in `text`, or None if there is none. What it was is then forgotten."""
        asked = after_wake_phrase(text)
        if asked is not None:
            self._follow_ups = 0
        elif text and utterance.speech_start <= self._awake_until and not is_courtesy(text):
            # A song or film may have started since. After the chime, the user is expected to talk.
            is_doubtful = self._follow_ups > 0 and self._is_pc_audible()
            asked = None if is_doubtful else text
        if asked is None:
            self._heard_until = utterance.speech_end - (_OVERLAP_S if utterance.cut else 0)
            return None
        turn.heard = True
        self._awake_until = 0.0
        if not asked:
            # The user may already have gone on.
            self._heard_until = utterance.speech_end
            self._play_chime(turn)
            self._stay_awake(turn)
            self._notice(turn, "Yes? I am listening.")
            return None
        self._on_state(JarvisState.LISTENING)
        self._on_state(JarvisState.TRANSCRIBING)
        return asked

    def _stay_awake(self, turn: Turn) -> None:
        # Locked, so that this cannot undo a stop.
        with self._latest_lock:
            if not turn.cancelled.is_set():
                self._awake_until = time.perf_counter() + _FOLLOW_UP_S

    def _expect_more(self, turn: Turn) -> None:
        self._follow_ups += 1
        if self._follow_ups <= _MAX_FOLLOW_UPS and not self._is_pc_audible():
            self._stay_awake(turn)

    def _close_conversation(self, turn: Turn) -> None:
        self._awake_until = 0.0
        self._play_chime(turn, closing=True)
        if not turn.standby:
            self._in_call = False
            self._say(turn, "call_ended", "Call ended")

    def _play_chime(self, turn: Turn, *, closing: bool = False) -> None:
        self._write(turn, chime(self._tts.sample_rate, closing=closing))
        self._output.drain(turn.cancelled)
        self._chime_end = self._output.last_audible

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
            waits = turn.hands_free and turn.until is None
            if waits and self._announcements and not self._segmenter.has_speech:
                return
            is_late = turn.until is not None and frame.end > turn.until
            if is_late and not self._segmenter.has_speech:
                return
            if turn.hands_free and turn.released is not None and frame.end > turn.released:
                return
            audible = self._output.last_audible
            if audible == self._chime_end or frame.end - FRAME_S >= audible + _ECHO_S:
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
