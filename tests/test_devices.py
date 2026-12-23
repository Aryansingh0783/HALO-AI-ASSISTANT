import subprocess
import sys
from types import SimpleNamespace

import pytest

from jarvis.audio import devices
from jarvis.audio.devices import AudioDeviceError, devices_in_use, list_devices


def _raw(name: str, inputs: int, outputs: int, host_api: int, rate: float) -> dict[str, object]:
    return {
        "name": name,
        "hostapi": host_api,
        "max_input_channels": inputs,
        "max_output_channels": outputs,
        "default_samplerate": rate,
    }


def _backend(*raw: dict[str, object]) -> SimpleNamespace:
    return SimpleNamespace(
        query_hostapis=lambda: ({"name": "MME"}, {"name": "WASAPI"}),
        query_devices=lambda: list(raw),
        default=SimpleNamespace(device=(0, 1)),
    )


def test_list_devices_maps_every_field() -> None:
    mic, speakers = list_devices(
        _backend(_raw("Mic", 1, 0, 0, 44100.0), _raw("Speakers", 0, 2, 1, 48000.0))
    )
    assert mic.model_dump() == {
        "index": 0,
        "name": "Mic",
        "host_api": "MME",
        "input_channels": 1,
        "output_channels": 0,
        "default_sample_rate": 44100.0,
        "is_default_input": True,
        "is_default_output": False,
    }
    assert speakers.model_dump() == {
        "index": 1,
        "name": "Speakers",
        "host_api": "WASAPI",
        "input_channels": 0,
        "output_channels": 2,
        "default_sample_rate": 48000.0,
        "is_default_input": False,
        "is_default_output": True,
    }


def test_line_breaks_in_names_are_flattened() -> None:
    (device,) = list_devices(_backend(_raw("Headset\r\n;(AirPods)", 1, 0, 0, 16000.0)))
    assert device.name == "Headset ;(AirPods)"


def test_query_failure_is_wrapped() -> None:
    def fail() -> None:
        raise OSError("PortAudio unavailable")

    with pytest.raises(AudioDeviceError, match="PortAudio unavailable"):
        list_devices(SimpleNamespace(query_hostapis=fail))


def test_backend_load_failure_is_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> None:
        raise OSError("PortAudio library not found")

    monkeypatch.setattr(devices, "_load_backend", fail)
    with pytest.raises(AudioDeviceError, match="library not found"):
        list_devices()


def test_importing_cli_does_not_load_audio() -> None:
    code = "import sys, jarvis.cli; sys.exit('sounddevice' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0  # noqa: S603


def test_new_devices_are_looked_for_only_while_none_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looked: list[bool] = []
    monkeypatch.setattr(devices, "_refresh", lambda: looked.append(True))
    with devices_in_use(), devices_in_use():
        assert len(looked) == 1
    with devices_in_use():
        assert len(looked) == 2


def test_a_failed_look_for_devices_is_reported_and_can_be_repeated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looked: list[bool] = []

    def fail() -> None:
        looked.append(True)
        raise RuntimeError("PortAudio")

    monkeypatch.setattr(devices, "_refresh", fail)
    for _ in range(2):
        with pytest.raises(AudioDeviceError), devices_in_use():
            pass
    assert len(looked) == 2
