"""Command-line entry point."""

import argparse
import contextlib
import io
import os
import sys
import unicodedata
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path
from threading import Thread
from typing import TYPE_CHECKING, Any, cast

from halo import __version__
from halo.audio.devices import AudioDevice, AudioDeviceError, list_devices
from halo.config import IS_PACKAGED

if TYPE_CHECKING:
    from halo.actions.registry import ToolSpec
    from halo.actions.screen import Target
    from halo.audio.loop import VoiceLoop
    from halo.brain.fast_path import Assistant
    from halo.brain.ollama_provider import OllamaProvider
    from halo.config import Settings
    from halo.controller import HaloState
    from halo.safety.approval import ApprovalProvider
    from halo.safety.audit import AuditRecord
    from halo.store import Store

# Services whose keys must not reach the apps that Halo opens.
_KEY_PREFIXES = ("ANTHROPIC_", "OPENAI_", "OPENROUTER_", "FIRECRAWL_", "GEMINI_", "GOOGLE_API_KEY")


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
    store: "Store | None" = None,
    on_target: "Callable[[Target], None]" = lambda _: None,
    extra: "Sequence[ToolSpec[Any]]" = (),
    extra_secrets: Sequence[str] = (),
) -> "Assistant":
    """Raises ValueError or SettingsError if the configuration is unusable.

    `extra` holds tools that only the caller can offer, and `extra_secrets` the keys they use, which
    are kept out of the audit log.
    """
    # Imported here so that the other commands do not wait for the SDK to load.
    from halo.actions.apps import AppList
    from halo.actions.catalog import OPTIONAL_TOOLS, build_specs
    from halo.actions.desktop import describe_windows
    from halo.actions.registry import ActionRegistry
    from halo.actions.windows import WindowsBackend
    from halo.brain.fast_path import Assistant
    from halo.brain.mock import DemoLLM
    from halo.brain.ollama_provider import MAX_CONVERSATION_TOKENS
    from halo.brain.router import MAX_CONTEXT_TOKENS, SYSTEM_PROMPT, LLMRouter
    from halo.config import Settings
    from halo.safety.approval import CliApprovalProvider
    from halo.safety.audit import AuditLogger
    from halo.safety.policy import SafetyPolicy
    from halo.services.models import open_eyes, open_provider, provider_key

    settings = settings or Settings()
    # Read once, then dropped, because every app that Halo opens would inherit it.
    for name in [name for name in os.environ if name.upper().startswith(_KEY_PREFIXES)]:
        del os.environ[name]
    key = None if mock else provider_key(settings)
    provider = DemoLLM() if mock else open_provider(settings, cancelled, key)
    uses_ollama = not mock and settings.llm_provider == "ollama"
    local = cast("OllamaProvider", provider) if uses_ollama else None
    environment_key = settings.anthropic_api_key
    known_key = environment_key.get_secret_value() if environment_key else ""
    secrets = [key or "", known_key, *extra_secrets]
    eyes = None if mock else open_eyes(settings, provider, cancelled)
    backend = WindowsBackend()
    apps = AppList(backend, settings.allowed_apps)
    specs = [
        *build_specs(
            backend,
            settings,
            cancelled,
            apps=apps,
            store=store,
            on_target=on_target,
            look=eyes.look if eyes else None,
        ),
        *extra,
    ]
    missing = OPTIONAL_TOOLS - {spec.name for spec in specs}
    overrides = {name: d for name, d in settings.policy_overrides().items() if name not in missing}
    registry = ActionRegistry(
        specs,
        SafetyPolicy(overrides, read_only=settings.read_only, full_control=settings.full_control),
        approver or CliApprovalProvider(),
        AuditLogger(settings.audit_path, secrets, on_write),
        cancelled,
    )
    # Models on this PC have less room.
    is_small = not mock and settings.model_is_local
    limit = MAX_CONVERSATION_TOKENS if is_small else MAX_CONTEXT_TOKENS
    # Only a model on this PC gets the titles without asking for them.
    knows_windows = is_small and settings.full_control and not settings.read_only
    router = LLMRouter(
        provider,
        registry,
        cancelled,
        limit,
        (lambda: describe_windows(backend)) if knows_windows else (lambda: ""),
    )
    if local is not None:
        local.preload(SYSTEM_PROMPT, router.tools)
    # Read ahead, so that the first app opens as quickly as the others.
    Thread(target=apps.names, name="find apps", daemon=True).start()

    def close() -> None:
        if local is not None:
            local.close()
        if eyes is not None:
            eyes.close()

    return Assistant(
        router,
        registry,
        apps,
        on_close=close,
        cancelled=cancelled,
        now=lambda: backend.now().replace(tzinfo=None),
    )


def _repl(router: "Assistant", read_line: Callable[[str], str]) -> int:
    from halo.audio.loop import is_stop_phrase
    from halo.brain.provider import LLMError
    from halo.safety.audit import AuditError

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
            # A request that is running is stopped with Ctrl+C, or Esc while Halo types.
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

    from halo.audio.interfaces import SpeechError
    from halo.audio.models import download, missing_files
    from halo.config import Settings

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

    from halo.audio.interfaces import SpeechError
    from halo.audio.mic_test import TEST_S, run_mic_test
    from halo.config import Settings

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


def _show_state(state: "HaloState") -> None:
    if state != "idle":
        print(f"[{state}]")


def _listen(*, mock: bool) -> int:
    from pydantic_settings import SettingsError

    from halo.audio.hotkey import HotkeyMonitor
    from halo.audio.interfaces import SpeechError
    from halo.audio.loop import AnnouncedApproval, summarize
    from halo.audio.session import open_loop
    from halo.config import Settings
    from halo.safety import approval
    from halo.safety.audit import AuditError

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


def _ui(*, mock: bool, hidden: bool) -> int:
    from functools import partial

    from pydantic_settings import SettingsError

    from halo.ui.app import run_ui

    try:
        return run_ui(partial(_build_router, mock=mock), hidden=hidden)
    except (ValueError, SettingsError) as exc:
        print(exc, file=sys.stderr)
        return 1


def _data_folder() -> Path:
    """Return the data folder although another setting is not valid."""
    from dotenv import dotenv_values

    from halo.config import DATA_HOME, ENV_PATH

    chosen = os.environ.get("HALO_DATA_DIR")
    if not chosen:
        with contextlib.suppress(OSError, ValueError):
            chosen = dotenv_values(ENV_PATH).get("HALO_DATA_DIR")
    folder = Path(chosen or DATA_HOME)
    return folder if folder.is_absolute() else DATA_HOME


def _quit() -> int:
    from pydantic_settings import SettingsError
    from PySide6.QtCore import QCoreApplication

    from halo.config import Settings
    from halo.ui.instance import quit_running

    # Damaged settings must not keep the installer from repairing or removing Halo.
    try:
        folder = Settings().data_dir
    except (ValueError, OSError, SettingsError):
        folder = _data_folder()
    app = QCoreApplication([])
    try:
        ended = quit_running(folder)
    except OSError:
        # None runs in a folder that cannot be used.
        ended = True
    finally:
        del app
    return 0 if ended else 1


def _check() -> int:
    from pydantic_settings import SettingsError

    from halo.config import Settings
    from halo.services.check import run_checks

    try:
        settings = Settings()
        results = list(run_checks(settings))
        report = "\n".join(map(str, results)) + "\n"
        if IS_PACKAGED:
            # The installed program has no console to print to.
            folder = settings.data_dir / "logs"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "check.txt").write_text(report, "utf-8")
    except (ValueError, OSError, SettingsError) as exc:
        report, results = f"{exc}\n", []
    if sys.stdout is not None:
        print(_printable(report), end="")
    return 0 if results and all(result.ok for result in results) else 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="halo", description="Windows voice assistant.")
    parser.add_argument("--version", action="version", version=f"halo {__version__}")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("devices", help="list audio input and output devices")
    chat = commands.add_parser("chat", help="talk to Halo by typing")
    chat.add_argument("--mock", action="store_true", help="use a keyword demo instead of a model")
    listen = commands.add_parser("listen", help="talk to Halo by voice, holding a key")
    listen.add_argument("--mock", action="store_true", help="use a keyword demo instead of a model")
    ui = commands.add_parser("ui", help="open the Halo window, with voice and approval cards")
    ui.add_argument("--mock", action="store_true", help="use a keyword demo instead of a model")
    ui.add_argument("--hidden", action="store_true", help="show only the tray icon at first")
    commands.add_parser("check", help="try speech, hand tracking and saved keys silently")
    commands.add_parser("quit", help="end the running Halo window")
    commands.add_parser("mic-test", help="check the microphone and speech recognition")
    commands.add_parser("setup-voice", help="download the speech models, after asking")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # Redirected streams use cp1252, which cannot represent every character.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")

    parser = _build_parser()
    if argv is None and IS_PACKAGED:
        # A double click on the installed program opens the window.
        argv = sys.argv[1:] or ["ui"]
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
        return _ui(mock=args.mock, hidden=args.hidden)
    if args.command == "check":
        return _check()
    if args.command == "quit":
        return _quit()
    if args.command == "mic-test":
        return _mic_test()
    if args.command == "setup-voice":
        return _setup_voice(input)
    parser.print_help()
    return 0
