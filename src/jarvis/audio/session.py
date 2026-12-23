"""Opens the microphone, the voice and their models as the settings ask for."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from jarvis.audio.devices import devices_in_use
from jarvis.audio.interfaces import SAMPLE_RATE, STT, TTS, VAD
from jarvis.controller import JarvisState, Line

if TYPE_CHECKING:
    from jarvis.audio.loop import VoiceLoop
    from jarvis.config import Settings


@contextmanager
def open_loop(
    settings: "Settings",
    *,
    show: Callable[[str], None],
    on_state: Callable[[JarvisState], None],
    on_line: Callable[[Line], None] = lambda _: None,
) -> Iterator["VoiceLoop"]:
    """Raises SpeechError or AudioDeviceError if something is missing."""
    from jarvis.audio.capture import MicrophoneInput
    from jarvis.audio.levels import Levels, Spectrum
    from jarvis.audio.loop import VoiceLoop
    from jarvis.audio.playback import SpeakerOutput
    from jarvis.audio.silent import NoMicrophone, NoVoice
    from jarvis.audio.stt import load_stt
    from jarvis.audio.tts import PiperTTS
    from jarvis.audio.vad import SileroVAD, UtteranceSegmenter

    vad: VAD
    stt: STT
    microphone: MicrophoneInput | NoMicrophone
    if settings.microphone:
        vad = SileroVAD(settings.models_dir)
        stt = load_stt(settings.stt_engine, settings.models_dir, settings.hotwords)
        microphone = MicrophoneInput(settings.input_device)
    else:
        vad = stt = microphone = NoMicrophone("The microphone is off. Type your request instead.")

    tts: TTS
    speaker: SpeakerOutput | NoVoice
    if settings.voice == "off":
        tts = speaker = NoVoice()
    else:
        tts = PiperTTS(settings.models_dir)
        speaker = SpeakerOutput(tts.sample_rate, settings.output_device)

    heard = Spectrum(SAMPLE_RATE, microphone.recent)
    spoken = Spectrum(tts.sample_rate, speaker.recent)
    loop = VoiceLoop(
        microphone,
        speaker,
        UtteranceSegmenter(vad),
        stt,
        tts,
        show=show,
        on_state=on_state,
        on_line=on_line,
        levels=lambda: Levels(heard.read(), spoken.read()),
        latency_path=settings.latency_path,
    )
    with devices_in_use(), microphone, speaker:
        yield loop
