import io

import pytest

from jarvis import __version__, cli
from jarvis.audio.devices import AudioDevice, AudioDeviceError


def _device(name: str = "Mic", inputs: int = 1, *, default: bool = False) -> AudioDevice:
    return AudioDevice(
        index=0,
        name=name,
        host_api="WASAPI",
        input_channels=inputs,
        output_channels=0,
        default_sample_rate=48000,
        is_default_input=default,
    )


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"jarvis {__version__}"


def test_no_command_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 0
    assert "devices" in capsys.readouterr().out


def test_devices_marks_default(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "list_devices", lambda: [_device(default=True)])
    assert cli.main(["devices"]) == 0
    assert "Mic [WASAPI] in=1 out=0 48000 Hz  <- default input" in capsys.readouterr().out


def test_devices_marks_default_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    speakers = _device("Speakers").model_copy(update={"is_default_output": True})
    monkeypatch.setattr(cli, "list_devices", lambda: [speakers])
    assert cli.main(["devices"]) == 0
    assert capsys.readouterr().out.rstrip().endswith("<- default output")


def test_devices_without_microphone_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "list_devices", lambda: [_device("Speakers", inputs=0)])
    assert cli.main(["devices"]) == 1
    assert "No microphone found" in capsys.readouterr().err


def test_devices_reports_backend_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail() -> list[AudioDevice]:
        raise AudioDeviceError("Could not query audio devices: boom")

    monkeypatch.setattr(cli, "list_devices", fail)
    assert cli.main(["devices"]) == 1
    assert "boom" in capsys.readouterr().err


def test_devices_survives_unencodable_name(monkeypatch: pytest.MonkeyPatch) -> None:
    buffer = io.BytesIO()
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(buffer, encoding="cp1252"))
    monkeypatch.setattr(cli, "list_devices", lambda: [_device("マイク")])
    assert cli.main(["devices"]) == 0
