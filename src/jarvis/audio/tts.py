"""Text to speech."""

import re
from collections.abc import Iterator
from pathlib import Path

from jarvis.audio.interfaces import Samples, SpeechError
from jarvis.audio.models import VOICE_FILE, require

# Brackets are removed as well because Piper reads [[...]] as raw phonemes.
_MARKUP = re.compile(r"^\s*#+\s|[*`\[\]<>~]+", re.M)


def speakable(text: str) -> str:
    return " ".join(_MARKUP.sub("", text).replace("_", " ").replace("|", " ").split())


class PiperTTS:
    def __init__(self, models_dir: Path) -> None:
        require(models_dir, VOICE_FILE)
        try:
            from piper_tts import PiperVoice

            self._voice = PiperVoice.load(models_dir / VOICE_FILE)
        except Exception as exc:
            raise SpeechError(f"Could not load the voice: {exc}") from exc
        self.sample_rate = self._voice.config.sample_rate

    def synthesize(self, text: str) -> Iterator[Samples]:
        try:
            for chunk in self._voice.synthesize(speakable(text)):
                yield chunk.audio_int16_array
        except Exception as exc:
            raise SpeechError(f"Speech synthesis failed: {type(exc).__name__}") from exc
