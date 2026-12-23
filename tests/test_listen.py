"""`jarvis listen` and `jarvis mic-test`, wired up with fake hardware and models."""

import io
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar, Self

import httpx2
import numpy as np
import pytest
from anthropic.types import Message

from jarvis import cli
from jarvis.actions.windows import WindowsBackend
from jarvis.audio import capture, hotkey, playback, stt, tts, vad, voicestudio
from jarvis.audio.interfaces import SpeechError
from jarvis.audio.session import open_loop
from jarvis.audio.stt import MockSTT
from jarvis.brain import anthropic_provider
from jarvis.brain.mock import DemoLLM, make_reply
from jarvis.brain.provider import RequestCancelled
from jarvis.config import Settings
from jarvis.safety import approval
from tests.conftest import FakeApprover, FakeConsole, Rows
from tests.voice_fakes import EnergyVAD, FakeInput, FakeOutput, FakeTTS, load_wav, to_frames

pytestmark = pytest.mark.usefixtures("opening_asks")


class FakeKeys:
    """Holds the talk key once. Tests fire further events through `handlers`."""

    handlers: ClassVar[dict[str, Callable[..., None]]] = {}

    def __init__(self, key: str, **handlers: Callable[..., None]) -> None:
        FakeKeys.handlers = handlers

    def __enter__(self) -> Self:
        self.handlers["on_press"](time.perf_counter() - 9.6)
        self.handlers["on_release"](time.perf_counter() - 8)
        return self

    def __exit__(self, *_: object) -> None:
        pass


@pytest.fixture
def output(monkeypatch: pytest.MonkeyPatch) -> FakeOutput:
    output = FakeOutput()

    def quit_after_the_answer() -> None:
        raise KeyboardInterrupt

    output.on_drain = quit_after_the_answer
    microphone = FakeInput([])
    monkeypatch.setattr(capture, "MicrophoneInput", lambda *_: microphone)
    monkeypatch.setattr(playback, "SpeakerOutput", lambda *_: output)
    monkeypatch.setattr(hotkey, "HotkeyMonitor", FakeKeys)
    monkeypatch.setattr(tts, "PiperTTS", lambda _: FakeTTS())
    monkeypatch.setattr(vad, "SileroVAD", lambda _: EnergyVAD())
    microphone.frames = to_frames(load_wav("what_time_is_it.wav"), time.perf_counter() - 10)
    return output


def _press_escape() -> None:
    FakeKeys.handlers["on_escape"]()
    # `listen` runs until the microphone fails, which the fake one does at the next press.
    threading.Timer(0.3, _press_talk_key).start()


def _press_talk_key() -> None:
    FakeKeys.handlers["on_press"](time.perf_counter())


def _hear(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr(stt, "load_stt", lambda *_: MockSTT([text]))


def test_listen_answers_a_spoken_question(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output: FakeOutput,
    audit_rows: Rows,
    audit_path: Path,
) -> None:
    _hear(monkeypatch, "What time is it?")
    assert cli.main(["listen", "--mock"]) == 0
    printed = capsys.readouterr().out
    assert "You: What time is it?" in printed and "Jarvis: " in printed
    assert [row["event"] for row in audit_rows()] == ["intent", "ok"]
    assert len(output.clips) == 1
    assert (audit_path.parent / "latency.jsonl").exists()


@pytest.mark.parametrize(("typed", "launches"), [("y", 1), ("", 0)])
def test_listen_opens_an_app_only_after_a_typed_yes(
    monkeypatch: pytest.MonkeyPatch, output: FakeOutput, typed: str, launches: int
) -> None:
    launched: list[str] = []
    prompt = approval.CliApprovalProvider
    monkeypatch.setattr(WindowsBackend, "launch", lambda self, path: launched.append(path))
    monkeypatch.setattr(approval, "cancellable_input", lambda _: lambda _: typed)
    monkeypatch.setattr(
        approval, "CliApprovalProvider", lambda read: prompt(read, lambda: True, lambda: None)
    )
    _hear(monkeypatch, "Open Notepad.")
    assert cli.main(["listen", "--mock"]) == 0
    assert len(launched) == launches


def test_listen_without_a_terminal_denies_approval(
    monkeypatch: pytest.MonkeyPatch, output: FakeOutput, audit_rows: Rows
) -> None:
    monkeypatch.setattr(WindowsBackend, "launch", lambda self, path: pytest.fail("launched"))
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    monkeypatch.setattr(approval, "msvcrt", None)
    _hear(monkeypatch, "Open Notepad.")
    cli.main(["listen", "--mock"])
    assert [row["event"] for row in audit_rows()] == ["denied"]


@pytest.mark.parametrize("interrupt", [_press_escape, _press_talk_key])
def test_interrupting_the_approval_prompt_denies_even_if_yes_follows(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output: FakeOutput,
    audit_rows: Rows,
    interrupt: Callable[[], None],
) -> None:
    """Runs the real prompt, so it also covers how `listen` connects the keys to it."""

    def interrupt_then_type_yes() -> None:
        if not console.keys:
            interrupt()
            console.keys = list("y\r")

    console = FakeConsole()
    prompt = approval.CliApprovalProvider

    def discard() -> None:
        console.when_idle = interrupt_then_type_yes

    monkeypatch.setattr(WindowsBackend, "launch", lambda self, path: pytest.fail("launched"))
    monkeypatch.setattr(approval, "msvcrt", console)
    monkeypatch.setattr(
        approval, "CliApprovalProvider", lambda read: prompt(read, lambda: True, discard)
    )
    _hear(monkeypatch, "Open Notepad.")
    assert cli.main(["listen", "--mock"]) == 1  # The next press finds no more fake audio.
    assert [row["event"] for row in audit_rows()] == ["denied"]
    assert "[awaiting approval]" in capsys.readouterr().out


def test_escape_while_thinking_stops_the_request(
    monkeypatch: pytest.MonkeyPatch, output: FakeOutput, audit_rows: Rows
) -> None:
    def think(self: DemoLLM, **_: object) -> Message:
        _press_escape()
        return make_reply("", ("get_time", {}))

    monkeypatch.setattr(DemoLLM, "complete", think)
    _hear(monkeypatch, "Do you have the time?")
    cli.main(["listen", "--mock"])
    assert audit_rows() == [] and output.clips == []


def test_cancellation_reaches_the_provider_the_router_and_the_registry(
    monkeypatch: pytest.MonkeyPatch, audit_rows: Rows
) -> None:
    given: list[object] = []

    def provider(*args: object) -> DemoLLM:
        given.append(args[-1])
        return DemoLLM()

    monkeypatch.setenv("JARVIS_LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(anthropic_provider, "AnthropicProvider", provider)
    monkeypatch.setattr(WindowsBackend, "launch", lambda self, path: pytest.fail("launched"))
    approver = FakeApprover(True)

    def cancelled() -> bool:
        return bool(approver.requests)

    with pytest.raises(RequestCancelled):
        cli._build_router(mock=False, approver=approver, cancelled=cancelled).ask("open notepad")
    assert given == [cancelled]
    assert [row["event"] for row in audit_rows()] == ["intent", "interrupted"]


@pytest.mark.parametrize("microphone", [True, False])
def test_nothing_is_opened_that_is_switched_off(
    monkeypatch: pytest.MonkeyPatch, microphone: bool
) -> None:
    """No models are set up here, so opening either would also fail."""
    monkeypatch.setattr(capture, "MicrophoneInput", lambda *_: pytest.fail("microphone opened"))
    monkeypatch.setattr(playback, "SpeakerOutput", lambda *_: pytest.fail("speaker opened"))
    settings = Settings().model_copy(update={"microphone": microphone, "voice": "off"})
    shown: list[str] = []
    session = open_loop(settings, show=shown.append, on_state=lambda _: None)
    if microphone:
        with pytest.raises(SpeechError), session:
            pass
        return
    with session as loop:
        loop.press(0)
        loop.run_turn(loop._presses.get_nowait(), None)  # type: ignore[arg-type]
    assert shown == ["The microphone is off. Type your request instead."]


@pytest.mark.parametrize("command", [["listen", "--mock"], ["mic-test"]])
def test_speech_cannot_control_the_terminal(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output: FakeOutput,
    command: list[str],
) -> None:
    source = FakeInput(to_frames(load_wav("what_time_is_it.wav"), time.perf_counter() + 0.1))
    if command == ["mic-test"]:
        monkeypatch.setattr(capture, "MicrophoneInput", lambda *_: source)
    _hear(monkeypatch, "time\x1b[2J\rnow")
    cli.main(command)
    printed = capsys.readouterr().out
    assert "time[2Jnow" in printed and "\x1b" not in printed


def test_configured_devices_are_opened(monkeypatch: pytest.MonkeyPatch, output: FakeOutput) -> None:
    opened: list[tuple[object, ...]] = []

    def microphone(*args: object) -> FakeInput:
        opened.append(args)
        return FakeInput([])

    def speaker(*args: object) -> FakeOutput:
        opened.append(args)
        return output

    monkeypatch.setattr(capture, "MicrophoneInput", microphone)
    monkeypatch.setattr(playback, "SpeakerOutput", speaker)
    monkeypatch.setenv("JARVIS_INPUT_DEVICE", "3")
    monkeypatch.setenv("JARVIS_OUTPUT_DEVICE", "Speakers, MME")
    _hear(monkeypatch, "")
    cli.main(["listen", "--mock"])
    cli.main(["mic-test"])
    assert opened == [(3,), (22_050, "Speakers, MME"), (3,)]


@pytest.mark.parametrize("command", [["listen", "--mock"], ["mic-test"]])
def test_missing_models_are_reported(
    capsys: pytest.CaptureFixture[str], command: list[str]
) -> None:
    assert cli.main(command) == 1
    assert "jarvis setup-voice" in capsys.readouterr().err


def test_listen_without_a_key_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], output: FakeOutput
) -> None:
    monkeypatch.setenv("JARVIS_LLM_PROVIDER", "anthropic")
    _hear(monkeypatch, "")
    assert cli.main(["listen"]) == 1
    assert "No Anthropic API key" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("audio", "status", "message"),
    [
        (load_wav("what_time_is_it.wav"), 0, "Heard: What time is it?"),
        (np.zeros(160_000, dtype=np.int16), 1, "only silence"),
        (np.full(160_000, 90, dtype=np.int16), 1, "no speech"),
    ],
)
def test_mic_test(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output: FakeOutput,
    audio: Any,
    status: int,
    message: str,
) -> None:
    _hear(monkeypatch, "What time is it?")
    padded = np.concatenate([audio, np.zeros(200_000, dtype=np.int16)])
    source = FakeInput(to_frames(padded, time.perf_counter()))
    monkeypatch.setattr(capture, "MicrophoneInput", lambda *_: source)
    assert cli.main(["mic-test"]) == status
    captured = capsys.readouterr()
    assert message in captured.out + captured.err


def test_text_chat_does_not_load_the_speech_stack() -> None:
    code = (
        "import sys, jarvis.cli, jarvis.config, jarvis.brain.router;"
        "sys.exit(any(m in sys.modules for m in ('numpy', 'onnxruntime', 'sounddevice')))"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0  # noqa: S603


def test_ctrl_c_while_a_command_loads_exits_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupt(**_: object) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_listen", interrupt)
    assert cli.main(["listen"]) == 0
    assert "Stopped." in capsys.readouterr().out


def test_voicestudio_speaks_when_chosen(
    output: FakeOutput, monkeypatch: pytest.MonkeyPatch
) -> None:
    sound = np.full(9_000, 5, dtype=np.int16).tobytes()
    transport = httpx2.MockTransport(
        lambda _: httpx2.Response(200, headers={"content-type": "audio/pcm"}, content=sound)
    )
    connect = voicestudio._connect
    monkeypatch.setattr(voicestudio, "_connect", lambda url, _: connect(url, transport))
    settings = Settings().model_copy(update={"voice": "voicestudio", "microphone": False})
    with open_loop(settings, show=lambda _: None, on_state=lambda _: None) as loop:
        deadline = time.perf_counter() + 5
        while not loop._approval and time.perf_counter() < deadline:
            time.sleep(0.01)
        assert loop._approval[0].tolist() == [5] * 9_000
