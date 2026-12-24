"""Audio device discovery."""

import ctypes
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock
from typing import Any

from pydantic import BaseModel


class AudioDeviceError(RuntimeError):
    """The audio system could not be queried."""


_users_lock = Lock()
_users = 0


class AudioDevice(BaseModel):
    index: int
    name: str
    host_api: str
    input_channels: int
    output_channels: int
    default_sample_rate: float
    is_default_input: bool = False
    is_default_output: bool = False


def _load_backend() -> Any:
    # Importing sounddevice initialises PortAudio, so keep it out of module import.
    import sounddevice

    return sounddevice


def _refresh() -> None:
    """Look for devices again, because PortAudio does so only when it starts."""
    if sd := sys.modules.get("sounddevice"):
        sd._terminate()
        sd._initialize()


@contextmanager
def devices_in_use() -> Iterator[None]:
    """Notice devices that came or went, unless a stream is open, which that would break."""
    global _users
    with _users_lock:
        if _users == 0:
            try:
                _refresh()
            except Exception as exc:
                raise AudioDeviceError(f"Could not look for audio devices: {exc}") from exc
        _users += 1
    try:
        yield
    finally:
        with _users_lock:
            _users -= 1


def count_microphones() -> int:
    """Unlike `list_devices`, this also notices changes while a stream is open."""
    return int(ctypes.windll.winmm.waveInGetNumDevs())


def list_devices(backend: Any | None = None) -> list[AudioDevice]:
    try:
        sd = backend if backend is not None else _load_backend()
        host_apis = sd.query_hostapis()
        raw_devices = sd.query_devices()
        default_input, default_output = sd.default.device
    except Exception as exc:
        raise AudioDeviceError(f"Could not query audio devices: {exc}") from exc

    return [
        AudioDevice(
            index=index,
            name=" ".join(raw["name"].split()),
            host_api=host_apis[raw["hostapi"]]["name"],
            input_channels=raw["max_input_channels"],
            output_channels=raw["max_output_channels"],
            default_sample_rate=raw["default_samplerate"],
            is_default_input=index == default_input,
            is_default_output=index == default_output,
        )
        for index, raw in enumerate(raw_devices)
    ]


def stream_options(
    device: int | str | None, kind: str, backend: Any | None = None
) -> tuple[Any, dict[str, Any]]:
    """Return the audio library and the arguments that open `device` at any sample rate."""
    sd = backend if backend is not None else _load_backend()
    try:
        info = sd.query_devices(device, kind)
    except ValueError:
        # Windows lists one device under several interfaces, so its name alone is ambiguous.
        if not isinstance(device, str):
            raise
        try:
            # Only this form lets an exact name win over a longer one that contains it.
            info = sd.query_devices(f"{device}, Windows WASAPI", kind)
        except ValueError:
            info = sd.query_devices(f"{device} Windows WASAPI", kind)
        device = info["index"]
    options: dict[str, Any] = {"device": device}
    host_api = sd.query_hostapis(info["hostapi"])["name"]
    if host_api == "Windows WASAPI":
        # Unlike the older Windows interfaces, WASAPI converts sample rates only on request.
        options["extra_settings"] = sd.WasapiSettings(auto_convert=True)
    return sd, options
