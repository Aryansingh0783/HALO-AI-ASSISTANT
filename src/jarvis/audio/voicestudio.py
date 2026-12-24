"""Text to speech by the VoiceStudio app on this PC."""

import re
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import suppress
from queue import Empty, SimpleQueue
from threading import Event, Lock, Thread

import httpx2
import numpy as np
from pydantic import BaseModel, ValidationError

from jarvis.audio.interfaces import TTS, Samples, SpeechError
from jarvis.audio.tts import speakable

_RATE = 24_000
_STYLE = "male, middle-aged, low pitch, british accent"
# The same number each time keeps the voice alike from answer to answer.
_SEED = 42
_MAX_INPUT = 4_000
_CONNECT_S = 0.5
# An answer that has not begun by then is spoken by the other voice.
_ANSWER_S = 4.0
# The first request after a pause loads the model, which can take 20 s.
_LOAD_S = 90.0
# VoiceStudio unloads its model after 15 minutes without use.
_COLD_AFTER_S = 600.0
_REFRESH_S = 500.0
# Short answers, such as "Opening Discord.", are kept and play at once the next time.
_MAX_KEPT = 64
_MAX_KEPT_TEXT = 80
_RETRY_S = 15.0
_CHUNK_BYTES = _RATE // 2
# How often a caller that waits for the first sound can give up.
_PULSE_S = 0.05
_NOTHING: Samples = np.zeros(0, dtype=np.int16)
_MAX_BYTES = 2 * _RATE * 600
_GONE = "VoiceStudio is not running or did not answer. Start it, or choose another voice."


class _Voice(BaseModel):
    id: str
    name: str
    type: str = ""


class _Voices(BaseModel):
    voices: list[_Voice]


def _connect(url: str, transport: httpx2.BaseTransport | None) -> httpx2.Client:
    # A proxy or a redirect could carry the text off this PC.
    return httpx2.Client(
        base_url=url,
        timeout=httpx2.Timeout(_ANSWER_S, connect=_CONNECT_S),
        trust_env=False,
        follow_redirects=False,
        transport=transport,
    )


def list_voices(url: str, transport: httpx2.BaseTransport | None = None) -> dict[str, str]:
    """Return the names of the user's own voices by id, or nothing if VoiceStudio is not running."""
    try:
        with _connect(url, transport) as client:
            reply = client.get("audio/voices")
            reply.raise_for_status()
            voices = _Voices.model_validate_json(reply.content).voices
    except (httpx2.HTTPError, ValidationError):
        return {}
    return {voice.id: voice.name for voice in voices if voice.type == "profile"}


def _parts(text: str) -> Iterator[str]:
    """Split a very long text after a sentence, or else after a word."""
    while len(text) > _MAX_INPUT:
        head = text[:_MAX_INPUT]
        ends = [match.end() for match in re.finditer(r"[.!?] ", head)]
        cut = ends[-1] if ends else head.rfind(" ") + 1 or _MAX_INPUT
        yield text[:cut]
        text = text[cut:]
    if text:
        yield text


class VoiceStudioTTS:
    """Speaks with `backup` while VoiceStudio is closed or still loads its model."""

    sample_rate = _RATE

    def __init__(
        self,
        url: str,
        voice: str = "",
        backup: TTS | None = None,
        *,
        keep_minutes: int = 60,
        speed: float = 1.0,
        tell: Callable[[str], None] = lambda _: None,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._voice = {"voice": voice} if voice else {"instruct": _STYLE}
        self._backup = backup
        self._tell = tell
        self._client = _connect(url, transport)
        self._lock = Lock()
        # Piper is not made for two threads at once.
        self._backup_lock = Lock()
        self._speed = speed
        self._loading = False
        self._closed = Event()
        self._keep_s = keep_minutes * 60.0
        self._used = time.monotonic()
        self._is_kept_warm = False
        self._spoken: OrderedDict[str, list[Samples]] = OrderedDict()
        self._told = False
        self._answered: float | None = None
        self._retry_at = 0.0

    def synthesize(self, text: str) -> Iterator[Samples]:
        """Yields empty samples while it waits, so that the caller can stop at any time."""
        text = speakable(text)
        self._used = time.monotonic()
        if (clips := self._spoken.get(text)) is not None:
            self._spoken.move_to_end(text)
            yield from clips
            return
        clips = []
        waiting = self._loading or time.monotonic() < self._retry_at
        if self._backup is None or not waiting:
            started = False
            try:
                for part in _parts(text):
                    patience = _ANSWER_S if self._backup else _LOAD_S
                    for samples in self._request_aside(part, patience):
                        started = started or samples.size > 0
                        if samples.size and len(text) <= _MAX_KEPT_TEXT:
                            clips.append(samples)
                        yield samples
                if clips:
                    self._spoken[text] = clips
                    if len(self._spoken) > _MAX_KEPT:
                        self._spoken.popitem(last=False)
                return
            except SpeechError as exc:
                self._failed()
                if self._backup is None or started:
                    raise
                self._tell_once(exc)
        with self._backup_lock:
            for samples in self._backup.synthesize(text):
                yield _resample(samples, self._backup.sample_rate)

    @property
    def speed(self) -> float:
        return self._speed

    @speed.setter
    def speed(self, value: float) -> None:
        self._speed = value
        self._spoken.clear()

    def _failed(self) -> None:
        self._retry_at = time.monotonic() + _RETRY_S
        # It may have been restarted, so the model has to be loaded again.
        self._answered = None

    def wake(self, then: Callable[[], None]) -> None:
        """Load the model in the background if it may be unloaded. `then` runs when a voice is
        ready, which is the other one if VoiceStudio does not answer the first time."""
        with self._lock:
            now = time.monotonic()
            warm = self._answered is not None and now - self._answered < _COLD_AFTER_S
            if warm or self._loading or self._closed.is_set():
                return
            self._loading = True
        Thread(target=self._load, args=[then], name="voicestudio", daemon=True).start()

    def _load(self, then: Callable[[], None]) -> None:
        try:
            for _ in self._request("Ready.", _LOAD_S):
                pass
            is_ready = True
        except SpeechError as exc:
            self._failed()
            is_ready = self._backup is not None and not self._told
            if not self._closed.is_set():
                self._tell_once(exc)
        finally:
            self._loading = False
        if is_ready and not self._closed.is_set():
            # Without the fixed phrases Jarvis still works.
            with suppress(SpeechError):
                then()
        self._keep_warm()

    def _keep_warm(self) -> None:
        """Keep the model from being unloaded until Jarvis was not used for a while."""
        with self._lock:
            if self._is_kept_warm:
                return
            self._is_kept_warm = True
        try:
            while (answered := self._answered) is not None:
                if self._closed.wait(max(0.0, answered + _REFRESH_S - time.monotonic())):
                    return
                if time.monotonic() - self._used > self._keep_s:
                    return
                if self._answered == answered:
                    for _ in self._request("Ready.", _LOAD_S):
                        pass
        except SpeechError:
            self._failed()
        finally:
            self._is_kept_warm = False

    def _tell_once(self, problem: SpeechError) -> None:
        if not self._told:
            self._told = True
            self._tell(f"{problem} John speaks until then." if self._backup else str(problem))

    def close(self) -> None:
        self._closed.set()
        self._client.close()

    def _request_aside(self, text: str, patience: float) -> Iterator[Samples]:
        """Like `_request`, on another thread, because a read cannot be interrupted."""
        came: SimpleQueue[Samples | SpeechError | None] = SimpleQueue()
        unwanted = Event()

        def fetch() -> None:
            try:
                for samples in self._request(text, patience):
                    if unwanted.is_set():
                        return
                    came.put(samples)
                came.put(None)
            except SpeechError as exc:
                came.put(exc)

        Thread(target=fetch, name="voicestudio-answer", daemon=True).start()
        try:
            while True:
                try:
                    item = came.get(timeout=_PULSE_S)
                except Empty:
                    yield _NOTHING
                    continue
                if item is None:
                    return
                if isinstance(item, SpeechError):
                    raise item
                yield item
        finally:
            unwanted.set()

    def _request(self, text: str, patience: float) -> Iterator[Samples]:
        body = {
            "model": "tts-1",
            "input": text,
            "response_format": "pcm",
            "seed": _SEED,
            "speed": self._speed,
            **self._voice,
        }
        timeout = httpx2.Timeout(patience, connect=_CONNECT_S)
        kept = b""
        total = 0
        try:
            with self._client.stream("POST", "audio/speech", json=body, timeout=timeout) as reply:
                kind = reply.headers.get("content-type", "")
                if reply.status_code != 200 or not kind.startswith("audio/pcm"):
                    raise SpeechError(f"VoiceStudio could not speak (error {reply.status_code}).")
                for data in reply.iter_bytes():
                    kept += data
                    total += len(data)
                    if total > _MAX_BYTES:
                        raise SpeechError("VoiceStudio sent too much audio.")
                    if len(kept) >= _CHUNK_BYTES:
                        whole = len(kept) // 2 * 2
                        yield np.frombuffer(kept[:whole], dtype="<i2").astype(np.int16)
                        kept = kept[whole:]
        except SpeechError:
            raise
        except (httpx2.HTTPError, httpx2.StreamError, RuntimeError) as exc:
            # A client that was closed meanwhile raises RuntimeError.
            raise SpeechError(_GONE) from exc
        if not total:
            raise SpeechError("VoiceStudio sent no audio.")
        if len(kept) > 1:
            yield np.frombuffer(kept[: len(kept) // 2 * 2], dtype="<i2").astype(np.int16)
        self._answered = time.monotonic()
        self._retry_at = 0.0
        self._told = False


def _resample(samples: Samples, rate: int) -> Samples:
    count = round(len(samples) * _RATE / rate)
    places = np.arange(count) * rate / _RATE
    return np.interp(places, np.arange(len(samples)), samples).astype(np.int16)
