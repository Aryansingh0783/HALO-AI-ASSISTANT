"""Text to speech by Kokoro, which runs on the processor of this PC."""

import json
import re
import unicodedata
from collections.abc import Iterator, Sequence
from pathlib import Path
from threading import Lock

import numpy as np

from halo.audio.interfaces import Samples, SpeechError
from halo.audio.models import KOKORO_DIR, require
from halo.audio.tts import speakable

RATE = 24_000
# espeak-ng's name for standard British English.
_ACCENT = "en-gb-x-rp"
_STYLE_SIZE = 256
# The model takes 510 signs. With fewer, a stop is noticed and the first sound comes sooner.
_MAX_SIGNS = 180
# "Done." alone sounds clipped, so short sentences are spoken together with the next one.
_MIN_SIGNS = 25
_QUIET = 0.01
_BEFORE_S = 0.03
_AFTER_S = 0.18

# How espeak-ng and Kokoro write the same sounds, longest first.
_SIGNS = (
    ("tʃ", "ʧ"),
    ("dʒ", "ʤ"),
    ("eɪ", "A"),
    ("aɪ", "I"),
    ("aʊ", "W"),
    ("ɔɪ", "Y"),
    ("əʊ", "Q"),
    ("eə", "ɛː"),
    ("iə", "ɪə"),
    ("ʲə", "jə"),
    ("ʲ", ""),
    ("ɐ", "ə"),
    ("r", "ɹ"),
    ("x", "k"),
    ("ç", "k"),
    ("ɬ", "l"),
    ("ʔ", "t"),
)
_SHORT = {
    "dr": "doctor",
    "mr": "mister",
    "mrs": "missus",
    "prof": "professor",
    "vs": "versus",
    "e.g": "for example",
    "i.e": "that is",
}
_SHORT_WORD = re.compile(
    rf"\b({'|'.join(re.escape(word) for word in _SHORT)})\.(?=\s+\S|$)", re.IGNORECASE
)
_MONEY = re.compile(
    r"(?P<a>\ba )?(?P<sign>[$€£])\s?(?P<number>\d+(?:,\d{3})*(?:\.\d+)?)"
    r"(?:(?P<short>k|m|bn|b|tn)\b| ?(?P<scale>thousand|million|billion|trillion)\b)?(?P<joined>-)?",
    re.IGNORECASE,
)
_CURRENCY = {"$": "dollar", "€": "euro", "£": "pound"}
_SCALE = {"k": "thousand", "m": "million", "b": "billion", "bn": "billion", "tn": "trillion"}
# Times of day only: not 1:02:03, "5:00 minutes" or a score.
_FULL_HOUR = re.compile(
    r"\b(?P<before>at|is|by|until|till|from|to|before|after|around|about) "
    r"(?P<hour>[01]?\d|2[0-3]):00(?![:\d]|\s*(?:min|sec|hour|long|left|remain))(?P<half>\s?[ap]\.?m\b)?",
    re.IGNORECASE,
)
_EARLY_MINUTE = re.compile(r"(?<![:\d])(\d{1,2}):0([1-9])(?![:\d])")


def _say_money(match: re.Match[str]) -> str:
    scale = match["scale"] or _SCALE.get((match["short"] or "").lower(), "")
    is_one = match["number"] == "1" and not scale
    # "A 20 dollar bill", but "20 dollars".
    ending = "" if is_one or match["a"] or match["joined"] else "s"
    words = [match["number"], scale, _CURRENCY[match["sign"]] + ending]
    return (match["a"] or "") + " ".join(filter(None, words)) + (" " if match["joined"] else "")


def _say_hour(match: re.Match[str]) -> str:
    hour = int(match["hour"])
    if match["half"]:
        said = f"{hour}{match['half']}"
    elif hour == 0:
        said = "midnight"
    else:
        said = f"{hour} o'clock" if hour <= 12 else f"{hour} hundred"
    return f"{match['before']} {said}"


def _write_out(text: str) -> str:
    """Write what espeak-ng reads badly the way people say it."""
    text = _SHORT_WORD.sub(lambda m: _SHORT[m[1].lower()], text)
    text = _MONEY.sub(_say_money, text)
    text = _FULL_HOUR.sub(_say_hour, text)
    text = re.sub(r"(?<![:\d])(\d+):00(?= ?(?:min|hour))", r"\1", text)
    return _EARLY_MINUTE.sub(r"\1 oh \2", text)


def _to_kokoro(sounds: str) -> str:
    sounds = unicodedata.normalize("NFC", sounds)
    for theirs, ours in _SIGNS:
        sounds = sounds.replace(theirs, ours)
    # The endings of "little" and "forty".
    sounds = re.sub(r"(?<=[tdpbkɡfvsz])əl\b", "ᵊl", sounds)
    sounds = re.sub(r"(?<=\w)ɪ\b", "i", sounds)
    # Without stress the voices swallow "I", "I'm" and "I'll".
    return re.sub(r"\bI(?=[mvld]?\b)", "ˌI", sounds)


def _cut(sounds: str, limit: int) -> int:
    """Where to end a part: after a mark, else after a word, and never close to an end."""
    end = min(limit, len(sounds) - _MIN_SIGNS)
    mark = max(sounds.rfind(mark, _MIN_SIGNS, end) for mark in ",;:.!?") + 1
    return mark or sounds.rfind(" ", _MIN_SIGNS, end) + 1 or end


def _group(sentences: Sequence[str]) -> Iterator[str]:
    """Join short sentences and cut long ones."""
    waiting = ""
    for sentence in sentences:
        waiting = f"{waiting} {sentence}".strip()
        while len(waiting) > _MAX_SIGNS:
            cut = _cut(waiting, _MAX_SIGNS)
            yield waiting[:cut].rstrip()
            waiting = waiting[cut:].lstrip()
        if len(waiting) >= _MIN_SIGNS:
            yield waiting
            waiting = ""
    if waiting:
        yield waiting


def _trim(sound: np.ndarray) -> np.ndarray:
    """Shorten the silence around the words."""
    loud = np.flatnonzero(np.abs(sound) > _QUIET)
    if not loud.size:
        return sound[:0]
    first = max(0, int(loud[0]) - round(_BEFORE_S * RATE))
    return sound[first : int(loud[-1]) + 1 + round(_AFTER_S * RATE)]


class KokoroTTS:
    sample_rate = RATE

    def __init__(self, models_dir: Path, voice: str, speed: float = 1.0) -> None:
        require(models_dir, KOKORO_DIR)
        folder = models_dir / KOKORO_DIR
        try:
            import onnxruntime
            from piper_tts.phonemize_espeak import ESPEAK_LOCK, EspeakPhonemizer

            vocabulary = json.loads((folder / "tokenizer.json").read_text("utf-8"))
            self._ids: dict[str, int] = vocabulary["model"]["vocab"]
            styles = np.fromfile(folder / f"bm_{voice}.bin", np.float32)
            self._styles = styles.reshape(-1, 1, _STYLE_SIZE)
            options = onnxruntime.SessionOptions()
            # Otherwise its threads keep the processor busy between two sentences.
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
            self._model = onnxruntime.InferenceSession(
                folder / "model.onnx", options, providers=["CPUExecutionProvider"]
            )
            self._espeak_lock = ESPEAK_LOCK
            self._espeak = EspeakPhonemizer()
        except Exception as exc:
            raise SpeechError(f"Could not load the voice: {exc}") from exc
        self.speed = speed
        self._lock = Lock()

    def synthesize(self, text: str) -> Iterator[Samples]:
        try:
            with self._espeak_lock:
                spoken = self._espeak.phonemize(_ACCENT, _write_out(speakable(text)))
            for part in _group([_to_kokoro("".join(sounds)) for sounds in spoken]):
                if (samples := self._speak(part)).size:
                    yield samples
        except Exception as exc:
            raise SpeechError(f"Speech synthesis failed: {type(exc).__name__}") from exc

    def _speak(self, sounds: str) -> Samples:
        ids = [self._ids[sign] for sign in sounds if sign in self._ids]
        if not ids:
            return np.zeros(0, dtype=np.int16)
        given = {
            "input_ids": np.array([[0, *ids, 0]], np.int64),
            # The style depends on the length of what is said.
            "style": self._styles[min(len(ids), len(self._styles) - 1)],
            "speed": np.array([self.speed], np.float32),
        }
        with self._lock:
            sound = self._model.run(None, given)[0]
        sound = _trim(np.ravel(sound))
        # One loud sound must not crackle.
        peak = max(1.0, float(np.abs(sound).max(initial=0)) / 0.95)
        samples: Samples = (sound / peak * 32767).astype(np.int16)
        return samples
