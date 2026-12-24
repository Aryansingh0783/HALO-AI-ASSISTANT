"""Tries each part of Halo in memory. Uses no microphone, speaker, camera or online service."""

from collections.abc import Callable, Iterator
from typing import NamedTuple

import numpy as np

from halo.audio.interfaces import SAMPLE_RATE, Samples
from halo.audio.kokoro import KokoroTTS
from halo.audio.models import missing_files
from halo.audio.stt import load_stt
from halo.config import Settings
from halo.credentials import load_api_key
from halo.services.pc import Ollama
from halo.vision.hands import HAND_FILES, HandTracker

_PHRASE = "What time is it?"


class Result(NamedTuple):
    name: str
    ok: bool
    detail: str

    def __str__(self) -> str:
        return f"{'OK  ' if self.ok else 'FAIL'}  {self.name}: {self.detail}"


def _speech(settings: Settings) -> str:
    if missing_files(settings.models_dir):
        return "not downloaded yet"
    voice = KokoroTTS(settings.models_dir, "lewis")
    spoken = np.concatenate(list(voice.synthesize(_PHRASE)))
    step = voice.sample_rate / SAMPLE_RATE
    times = np.arange(int(len(spoken) / step)) * step
    heard: Samples = np.interp(times, np.arange(len(spoken)), spoken).astype(np.int16)
    text = load_stt(settings.stt_engine, settings.models_dir, []).transcribe(heard)
    if "time" not in text.lower():
        raise ValueError("The spoken test sentence was not recognised.")
    return "speaks and understands"


def _hands(settings: Settings) -> str:
    if missing_files(settings.models_dir, HAND_FILES):
        return "not downloaded yet"
    HandTracker(settings.models_dir).find(np.zeros((480, 640, 3), np.uint8))
    return "ready"


def _keys(settings: Settings) -> str:
    load_api_key()
    return "Windows Credential Manager answers"


def _local_ai(settings: Settings) -> str:
    ollama = Ollama()
    models = ollama.models()
    if models is not None:
        return f"Ollama runs with {len(models)} models"
    return "Ollama is installed" if ollama.program() else "Ollama is not installed"


def run_checks(settings: Settings) -> Iterator[Result]:
    checks: dict[str, Callable[[Settings], str]] = {
        "Speech": _speech,
        "Hand tracking": _hands,
        "Saved keys": _keys,
        "Local AI": _local_ai,
    }
    for name, check in checks.items():
        try:
            yield Result(name, True, check(settings))
        except Exception as exc:  # noqa: BLE001
            yield Result(name, False, f"{type(exc).__name__}: {exc}")
