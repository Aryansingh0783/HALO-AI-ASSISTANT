"""Command-line entry point."""

import argparse
import io
import sys
import unicodedata
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from jarvis import __version__
from jarvis.audio.devices import AudioDevice, AudioDeviceError, list_devices

if TYPE_CHECKING:
    from jarvis.brain.router import LLMRouter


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


def _build_router(*, mock: bool) -> "LLMRouter":
    """Raises ValueError or SettingsError if the configuration is unusable."""
    # Imported here so that the other commands do not wait for the SDK to load.
    from jarvis.actions.apps import open_app_spec
    from jarvis.actions.registry import ActionRegistry
    from jarvis.actions.system import get_system_status_spec, get_time_spec
    from jarvis.actions.windows import WindowsBackend
    from jarvis.brain.anthropic_provider import AnthropicProvider, build_client
    from jarvis.brain.mock import DemoLLM
    from jarvis.brain.provider import LLMProvider
    from jarvis.brain.router import LLMRouter
    from jarvis.config import PROJECT_ROOT, Settings
    from jarvis.safety.approval import CliApprovalProvider
    from jarvis.safety.audit import AuditLogger
    from jarvis.safety.policy import SafetyPolicy

    settings = Settings()
    key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else ""
    provider: LLMProvider
    if mock:
        provider = DemoLLM()
    elif key:
        provider = AnthropicProvider(build_client(key), settings.llm_model)
    else:
        raise ValueError(
            f"No Anthropic API key. Set ANTHROPIC_API_KEY in {PROJECT_ROOT / '.env'}, "
            "or run `jarvis chat --mock` to try it without a model."
        )
    backend = WindowsBackend()
    registry = ActionRegistry(
        [
            get_time_spec(backend),
            get_system_status_spec(backend),
            open_app_spec(backend, settings.allowed_apps),
        ],
        SafetyPolicy(settings.tool_overrides),
        CliApprovalProvider(),
        AuditLogger(settings.audit_path, secrets=[key]),
    )
    return LLMRouter(provider, registry)


def _repl(router: "LLMRouter", read_line: Callable[[str], str]) -> int:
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
    return _repl(router, input)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jarvis", description="Windows voice assistant.")
    parser.add_argument("--version", action="version", version=f"jarvis {__version__}")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("devices", help="list audio input and output devices")
    chat = commands.add_parser("chat", help="talk to Jarvis by typing")
    chat.add_argument("--mock", action="store_true", help="use a keyword demo instead of a model")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # Redirected streams use cp1252, which cannot represent every character.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")

    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "devices":
        return _show_devices()
    if args.command == "chat":
        return _chat(mock=args.mock)
    parser.print_help()
    return 0
