"""Command-line entry point."""

import argparse
import io
import os
import sys
import unicodedata
from collections.abc import Callable, Sequence
from contextlib import closing
from typing import TYPE_CHECKING

from jarvis import __version__
from jarvis.audio.devices import AudioDevice, AudioDeviceError, list_devices

if TYPE_CHECKING:
    from jarvis.audio.loop import VoiceLoop
    from jarvis.brain.fast_path import Assistant
    from jarvis.config import Settings
    from jarvis.controller import JarvisState
    from jarvis.safety.approval import ApprovalProvider
    from jarvis.safety.audit import AuditRecord


def _format_device(device: AudioDevice) -> str:
    defaults = [
        label
        for label, is_default in (
            ("default input", device.is_default_input),
            ("default output", device.is_default_output),
        )
        if is_default
    ]
    suffix = f"  <- {', '.join(defaults)}" if defaults else ""
    return (
        f"{device.index:>3}  {device.name} [{device.host_api}] "
        f"in={device.input_channels} out={device.output_channels} "
        f"{device.default_sample_rate:.0f} Hz{suffix}"
    )


def _show_devices() -> int:
    try:
        devices = list_devices()
    except AudioDeviceError as exc:
        print(exc, file=sys.stderr)
        return 1
    for device in devices:
        print(_format_device(device))
    if not any(device.input_channels for device in devices):
        print(
            "No microphone found. Check the connection and Windows microphone privacy settings.",
            file=sys.stderr,
        )
        return 1
    return 0


def _printable(text: str) -> str:
    """Drop control characters, which could fake an approval prompt or hide text."""
    return "".join(c for c in text if c in "\n\t" or not unicodedata.category(c).startswith("C"))


def _build_router(
    *,
    mock: bool,
    settings: "Settings | None" = None,
    approver: "ApprovalProvider | None" = None,
    cancelled: Callable[[], bool] = lambda: False,
    on_write: "Callable[[AuditRecord], None]" = lambda _: None,
) -> "Assistant":
    """Raises ValueError or SettingsError if the configuration is unusable."""
    # Imported here so that the other commands do not wait for the SDK to load.
    from jarvis.actions.catalog import build_specs
    from jarvis.actions.registry import ActionRegistry
    from jarvis.actions.windows import WindowsBackend
    from jarvis.brain.anthropic_provider import AnthropicProvider, build_client
    from jarvis.brain.fast_path import Assistant
    from jarvis.brain.mock import DemoLLM
    from jarvis.brain.ollama_provider import MAX_CONVERSATION_TOKENS, OllamaProvider
    from jarvis.brain.provider import LLMProvider
    from jarvis.brain.router import MAX_CONTEXT_TOKENS, LLMRouter
    from jarvis.config import PROJECT_ROOT, Settings
    from jarvis.credentials import load_api_key
    from jarvis.safety.approval import CliApprovalProvider
    from jarvis.safety.audit import AuditLogger
    from jarvis.safety.policy import SafetyPolicy

    settings = settings or Settings()
    # Read once, then dropped, because every app that Jarvis opens would inherit it.
    for name in [name for name in os.environ if name.upper().startswith("ANTHROPIC_")]:
        del os.environ[name]
    if settings.anthropic_api_key:
        key = settings.anthropic_api_key.get_secret_value()
    else:
        key = "" if mock or settings.model_is_local else load_api_key() or ""
    provider: LLMProvider
    local: OllamaProvider | None = None
    if mock:
        provider = DemoLLM()
    elif settings.model_is_local:
        provider = local = OllamaProvider(
            settings.ollama_model,
            keep_loaded_minutes=settings.ollama_keep_minutes,
            cancelled=cancelled,
        )
    elif key:
        provider = AnthropicProvider(build_client(key), settings.llm_model, cancelled)
    else:
        raise ValueError(
            "No Anthropic API key. Add one in the settings window of `jarvis ui`, or set "
            f"ANTHROPIC_API_KEY in {PROJECT_ROOT / '.env'}. "
            "Or choose the free model on this PC there. To try Jarvis without a model, add --mock."
        )
    registry = ActionRegistry(
        build_specs(WindowsBackend(), settings, cancelled),
        SafetyPolicy(settings.tool_overrides),
        approver or CliApprovalProvider(),
        AuditLogger(settings.audit_path, [key], on_write),
        cancelled,
    )
    limit = MAX_CONVERSATION_TOKENS if local else MAX_CONTEXT_TOKENS
    router = LLMRouter(provider, registry, cancelled, limit)
    if local is not None:
        local.preload()
    return Assistant(
        router,
        registry,
        settings.allowed_apps,
        on_close=local.close if local else lambda: None,
        cancelled=cancelled,
    )


def _repl(router: "Assistant", read_line: Callable[[str], str]) -> int:
    from jarvis.audio.loop import is_stop_phrase
    from jarvis.brain.provider import LLMError
    from jarvis.safety.audit import AuditError

    print("Type a request, /new for a fresh conversation, or exit.")
    while True:
        try:
            text = read_line("> ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if text.lower() in {"exit", "quit"}:
            return 0
        if text.lower() == "/new":
            router.reset()
            print("Started a fresh conversation.")
            continue
        if not text:
            continue
        if is_stop_phrase(text):
            # A request that is running is stopped with Ctrl+C, or Esc while Jarvis types.
            print("Nothing is running.")
            continue
        try:
            print(_printable(router.ask(text)))
        except KeyboardInterrupt:
            print("Cancelled.")
        except LLMError as exc:
            print(_printable(str(exc)), file=sys.stderr)
        except AuditError as exc:
            print(f"Stopping, because actions cannot be recorded. {exc}", file=sys.stderr)
            return 1


def _chat(*, mock: bool) -> int:
    from pydantic_settings import SettingsError

    try:
        router = _build_router(mock=mock)
    except (ValueError, SettingsError) as exc:
        print(exc, file=sys.stderr)
        return 1
    with closing(router):
        return _repl(router, input)


def _setup_voice(read_line: Callable[[str], str]) -> int:
    from pydantic_settings import SettingsError

    from jarvis.audio.interfaces import SpeechError
    from jarvis.audio.models import download, missing_files
    from jarvis.config import Settings

    try:
        folder = Settings().models_dir
        missing = missing_files(folder)
        if not missing:
            print(f"The speech models are already in {folder}.")
            return 0
        print(f"To download from huggingface.co into {folder}:")
        for file in missing:
            print(f"  {file.size / 1e6:>7.1f} MB  {file.url}")
        total = sum(file.size for file in missing) / 1e6
        if read_line(f"Download {total:.0f} MB? [y/N] ").strip().lower() not in {"y", "yes"}:
            print("Nothing was downloaded.")
            return 1
        for file in missing:

            def show(received: int, size: int = file.size, path: str = file.path) -> None:
                print(f"\r  {path}: {100 * received // size}%", end="", flush=True)

            download(file, folder, show)
            print()
    except (EOFError, KeyboardInterrupt):
        print("\nStopped.")
        return 1
    except (SpeechError, ValueError, SettingsError) as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 1
    print("The speech models are ready.")
    return 0


def _mic_test() -> int:
    from pydantic_settings import SettingsError

    from jarvis.audio.interfaces import SpeechError
    from jarvis.audio.mic_test import TEST_S, run_mic_test
    from jarvis.config import Settings

    try:
        result = run_mic_test(
            Settings(),
            on_ready=lambda: print(f"Say something, then pause. You have {TEST_S} seconds."),
        )
    except KeyboardInterrupt:
        return 0
    except (AudioDeviceError, SpeechError, ValueError, SettingsError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Peak level: {result.peak_percent}%")
    heard = result.text is not None
    print(_printable(str(result)), file=sys.stdout if heard else sys.stderr)
    return 0 if heard else 1


def _show_state(state: "JarvisState") -> None:
    if state != "idle":
        print(f"[{state}]")


def _listen(*, mock: bool) -> int:
    from pydantic_settings import SettingsError

    from jarvis.audio.hotkey import HotkeyMonitor
    from jarvis.audio.interfaces import SpeechError
    from jarvis.audio.loop import AnnouncedApproval, summarize
    from jarvis.audio.session import open_loop
    from jarvis.config import Settings
    from jarvis.safety import approval
    from jarvis.safety.audit import AuditError

    loop: VoiceLoop | None = None
    try:
        settings = Settings().model_copy(update={"microphone": True})
        print("Loading the speech models...")
        with open_loop(
            settings, show=lambda text: print(_printable(text)), on_state=_show_state
        ) as loop:
            prompt = approval.CliApprovalProvider(approval.cancellable_input(loop.cancelled))
            router = _build_router(
                mock=mock,
                settings=settings,
                approver=AnnouncedApproval(loop, prompt),
                cancelled=loop.cancelled,
            )
            with HotkeyMonitor(
                settings.ptt_key,
                on_press=loop.press,
                on_release=loop.release,
                on_escape=loop.cancel,
            ):
                print(
                    f"Hold {settings.ptt_key} and speak. Press it again or Esc to interrupt. "
                    "Ctrl+C quits."
                )
                with closing(router):
                    loop.run(router)
        return 0
    except KeyboardInterrupt:
        print("Stopped.")
        return 0
    except AuditError as exc:
        print(f"Stopping, because actions cannot be recorded. {exc}", file=sys.stderr)
        return 1
    except (AudioDeviceError, SpeechError, ValueError, SettingsError) as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        if loop is not None and loop.timings:
            print(summarize(loop.timings))


def _ui(*, mock: bool) -> int:
    from functools import partial

    from pydantic_settings import SettingsError

    from jarvis.ui.app import run_ui

    try:
        return run_ui(partial(_build_router, mock=mock))
    except (ValueError, SettingsError) as exc:
        print(exc, file=sys.stderr)
        return 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jarvis", description="Windows voice assistant.")
    parser.add_argument("--version", action="version", version=f"jarvis {__version__}")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("devices", help="list audio input and output devices")
    chat = commands.add_parser("chat", help="talk to Jarvis by typing")
    chat.add_argument("--mock", action="store_true", help="use a keyword demo instead of a model")
    listen = commands.add_parser("listen", help="talk to Jarvis by voice, holding a key")
    listen.add_argument("--mock", action="store_true", help="use a keyword demo instead of a model")
    ui = commands.add_parser("ui", help="open the Jarvis window, with voice and approval cards")
    ui.add_argument("--mock", action="store_true", help="use a keyword demo instead of a model")
    commands.add_parser("mic-test", help="check the microphone and speech recognition")
    commands.add_parser("setup-voice", help="download the speech models, after asking")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # Redirected streams use cp1252, which cannot represent every character.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")

    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return _run(parser, args)
    except KeyboardInterrupt:
        # Reached only while a command is still loading; each one handles Ctrl+C from then on.
        print("Stopped.")
        return 0


def _run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    if args.command == "devices":
        return _show_devices()
    if args.command == "chat":
        return _chat(mock=args.mock)
    if args.command == "listen":
        return _listen(mock=args.mock)
    if args.command == "ui":
        return _ui(mock=args.mock)
    if args.command == "mic-test":
        return _mic_test()
    if args.command == "setup-voice":
        return _setup_voice(input)
    parser.print_help()
    return 0
