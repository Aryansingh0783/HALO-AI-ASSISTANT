"""Command-line entry point."""

import argparse
import io
import sys
from collections.abc import Sequence

from jarvis import __version__
from jarvis.audio.devices import AudioDevice, AudioDeviceError, list_devices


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


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jarvis", description="Windows voice assistant.")
    parser.add_argument("--version", action="version", version=f"jarvis {__version__}")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("devices", help="list audio input and output devices")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # Device names can hold characters that a redirected cp1252 stream cannot encode.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")

    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "devices":
        return _show_devices()
    parser.print_help()
    return 0
