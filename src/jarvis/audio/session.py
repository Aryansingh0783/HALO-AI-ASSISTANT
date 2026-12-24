"""Opens the microphone, the voice and their models as the settings ask for."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from jarvis.audio.devices import devices_in_use
from jarvis.audio.interfaces import SAMPLE_RATE, STT, TTS, VAD, SpeechError
from jarvis.controller import JarvisState, Line

if TYPE_CHECKING:
    from jarvis.audio.loop import VoiceLoop
    from jarvis.audio.voicestudio import VoiceStudioTTS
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
    from jarvis.audio.wake import is_pc_audible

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
    studio: VoiceStudioTTS | None = None
    speaker: SpeakerOutput | NoVoice
    if settings.voice == "off":
        tts = speaker = NoVoice()
    else:
        if settings.voice == "voicestudio":
            tts = studio = _open_voicestudio(settings, show)
        else:
            tts = PiperTTS(settings.models_dir)
        speaker = SpeakerOutput(tts.sample_rate, settings.output_device)

    def enter(state: JarvisState) -> None:
        if studio is not None and state in {JarvisState.LISTENING, JarvisState.THINKING}:
            studio.wake(loop.prepare_phrases)
        on_state(state)

    heard = Spectrum(SAMPLE_RATE, microphone.recent)
    spoken = Spectrum(tts.sample_rate, speaker.recent)
    loop = VoiceLoop(
        microphone,
        speaker,
        UtteranceSegmenter(vad),
        stt,
        tts,
        show=show,
        on_state=enter,
        on_line=on_line,
        levels=lambda: Levels(heard.read(), spoken.read()),
        latency_path=settings.latency_path,
        phrases_later=studio is not None,
        wake_word=settings.microphone and settings.wake_word,
        is_pc_audible=is_pc_audible,
    )
    try:
        if studio is not None:
            # Its model may take a while to load, and the other voice speaks until then.
            studio.wake(loop.prepare_phrases)
        with devices_in_use(), microphone, speaker:
            yield loop
    finally:
        if studio is not None:
            studio.close()


def _open_voicestudio(settings: "Settings", show: Callable[[str], None]) -> "VoiceStudioTTS":
    from jarvis.audio.tts import PiperTTS
    from jarvis.audio.voicestudio import VoiceStudioTTS

    try:
        backup = PiperTTS(settings.models_dir)
    except SpeechError:
        backup = None
    return VoiceStudioTTS(
        settings.voicestudio_url,
        settings.voicestudio_voice,
        backup,
        keep_minutes=settings.ollama_keep_minutes,
        speed=settings.voice_speed,
        tell=show,
    )
