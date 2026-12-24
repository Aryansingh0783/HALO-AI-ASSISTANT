"""Finding "Hey Halo" in recognised speech, and the sound that answers it."""

import re
import time
from _ctypes import COMError
from typing import Any

import numpy as np

from halo.audio.interfaces import Samples

# Speech recognition writes "Hey Halo" as "Hey hello" about half the time. Two greetings in a row
# are rare enough to take that as the name, but not after "hi" or "hello", where they are common.
_HEARD = r"(?:halo|hallo|hallow|hello|helo|hela)"
_WAKE = re.compile(
    # "A" is what a faint "hey" sounds like, but only at the start, as people also say "a halo".
    rf"(?:(?:\b(?:hey|hay|ok|okay|yo)|^\W*a)\W+{_HEARD}|\b(?:hi|hello)\W+halo)\b[\s,.!?:;…-]*",
    re.I,
)
_CLOSING = frozenset(
    {"go to sleep", "stop listening", "that's all", "that is all", "that will be all", "goodbye"}
)
# Said after a pause, these belong to the request before.
_COURTESY = frozenset({"please", "thanks", "thank you", "um", "uh", "hmm"})
_FILLER = r"(?:ok|okay|alright|no|nope|thanks|thank you|halo|hallo|hello|please|now|for now)"
_LOUD = 0.01


def after_wake_phrase(text: str) -> str | None:
    """Return what follows "Hey Halo", which can be nothing, or None if nobody said it."""
    match = _WAKE.search(text)
    if match is None:
        return None
    # "Halo, play" can be heard as "Halo plays".
    return re.sub(r"^plays\b", "play", text[match.end() :].strip())


def is_closing(text: str) -> bool:
    """Whether the user is done talking to Halo for now."""
    return re.sub(rf"^(?:{_FILLER} )+|(?: {_FILLER})+$", "", _words(text)) in _CLOSING


def is_courtesy(text: str) -> bool:
    return re.sub(r" (?:halo|hallo|hello)$", "", _words(text)) in _COURTESY


def _words(text: str) -> str:
    return " ".join(re.sub(r"[^\w' ]", " ", text.casefold().replace("’", "'")).split())


def chime(rate: int, *, closing: bool = False) -> Samples:
    """Two short notes, rising when Halo starts to listen and falling when it stops."""
    notes = (880.0, 587.0) if closing else (587.0, 880.0)
    at = np.arange(round(rate * 0.09)) / rate
    fade = np.sin(np.pi * at / at[-1]) ** 0.5
    parts = [np.sin(2 * np.pi * hertz * at) * fade for hertz in notes]
    notes_in_a_row: Samples = (np.concatenate(parts) * 5000).astype(np.int16)
    return notes_in_a_row


def is_pc_audible() -> bool:
    """Whether another program is playing sound, which the microphone could take for speech."""
    try:
        from pycaw.api.endpointvolume import IAudioMeterInformation
        from pycaw.utils import AudioUtilities

        speakers: Any = AudioUtilities.GetSpeakers()
        meter = speakers._dev.Activate(IAudioMeterInformation._iid_, 23, None).QueryInterface(
            IAudioMeterInformation
        )
        for _ in range(3):
            time.sleep(0.04)
            if meter.GetPeakValue() > _LOUD:
                return True
    except (COMError, OSError, AttributeError, ImportError):
        # Then "Hey Halo" is needed again, which is the careful choice.
        return True
    return False
