"""Speech to text."""

from collections.abc import Iterable
from importlib import import_module
from pathlib import Path
from typing import Any

from jarvis.audio.interfaces import SAMPLE_RATE, STT, Samples, SpeechError, to_float
from jarvis.audio.models import PARAKEET_DIR, require

WHISPER_DIR = "faster-whisper-base.en"
_WHISPER_FILES = ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")


class ParakeetSTT:
    def __init__(self, models_dir: Path) -> None:
        require(models_dir, PARAKEET_DIR)
        try:
            import onnx_asr

            self._model = onnx_asr.load_model(
                "nemo-conformer-tdt",
                models_dir / PARAKEET_DIR,
                quantization="int8",
                providers=["CPUExecutionProvider"],
            )
        except Exception as exc:
            raise SpeechError(f"Could not load Parakeet: {exc}") from exc

    def transcribe(self, samples: Samples) -> str:
        try:
            text: str = self._model.recognize(to_float(samples), sample_rate=SAMPLE_RATE)
        except Exception as exc:
            raise SpeechError(f"Speech recognition failed: {type(exc).__name__}") from exc
        return text.strip()


class WhisperSTT:
    """Fallback for PCs where Parakeet does not run. Needs `uv sync --extra whisper`."""

    def __init__(self, models_dir: Path, hotwords: Iterable[str], module: Any = None) -> None:
        folder = models_dir / WHISPER_DIR
        # Checked here because faster-whisper downloads a missing tokenizer without asking.
        if not all((folder / name).is_file() for name in _WHISPER_FILES):
            raise SpeechError(
                f"Put {', '.join(_WHISPER_FILES)} of Systran/faster-whisper-base.en from "
                f"Hugging Face in {folder}."
            )
        try:
            module = module or import_module("faster_whisper")
        except ImportError as exc:
            raise SpeechError(
                "faster-whisper is not installed. Run `uv sync --extra whisper`."
            ) from exc
        self._hotwords = ", ".join(hotwords)
        try:
            self._model = module.WhisperModel(
                str(folder), device="cpu", compute_type="int8", local_files_only=True
            )
        except Exception as exc:
            raise SpeechError(f"Could not load faster-whisper: {exc}") from exc

    def transcribe(self, samples: Samples) -> str:
        try:
            segments, _ = self._model.transcribe(
                to_float(samples),
                language="en",
                beam_size=1,
                hotwords=self._hotwords,
                condition_on_previous_text=False,
            )
            return " ".join(segment.text.strip() for segment in segments).strip()
        except Exception as exc:
            raise SpeechError(f"Speech recognition failed: {type(exc).__name__}") from exc


class MockSTT:
    """Returns scripted transcripts and records the audio it was given."""

    def __init__(self, replies: Iterable[str | BaseException]) -> None:
        self._replies = iter(replies)
        self.heard: list[Samples] = []

    def transcribe(self, samples: Samples) -> str:
        self.heard.append(samples)
        reply = next(self._replies)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def load_stt(engine: str, models_dir: Path, hotwords: Iterable[str]) -> STT:
    if engine == "whisper":
        return WhisperSTT(models_dir, hotwords)
    return ParakeetSTT(models_dir)
