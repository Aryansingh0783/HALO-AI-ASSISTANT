"""Opens the microphone, the voice and their models as the settings ask for."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from halo.audio.devices import devices_in_use
from halo.audio.interfaces import SAMPLE_RATE, STT, TTS, VAD, SpeechError
from halo.controller import HaloState, Line

if TYPE_CHECKING:
    from halo.audio.loop import VoiceLoop
    from halo.audio.voicestudio import VoiceStudioTTS
    from halo.config import Settings


@contextmanager
def open_loop(
    settings: "Settings",
    *,
    show: Callable[[str], None],
    on_state: Callable[[HaloState], None],
    on_line: Callable[[Line], None] = lambda _: None,
) -> Iterator["VoiceLoop"]:
    """Raises SpeechError or AudioDeviceError if something is missing."""
    from halo.audio.capture import MicrophoneInput
    from halo.audio.kokoro import KokoroTTS
    from halo.audio.levels import Levels, Spectrum
    from halo.audio.loop import VoiceLoop
    from halo.audio.playback import SpeakerOutput
    from halo.audio.silent import NoMicrophone, NoVoice
    from halo.audio.stt import load_stt
    from halo.audio.vad import SileroVAD, UtteranceSegmenter
    from halo.audio.wake import is_pc_audible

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
            tts = KokoroTTS(settings.models_dir, settings.voice, settings.voice_speed)
        speaker = SpeakerOutput(tts.sample_rate, settings.output_device)

    def enter(state: HaloState) -> None:
        if studio is not None and state in {HaloState.LISTENING, HaloState.THINKING}:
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
    from halo.audio.kokoro import KokoroTTS
    from halo.audio.voicestudio import VoiceStudioTTS

    try:
        backup = KokoroTTS(settings.models_dir, "lewis", settings.voice_speed)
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
