from pathlib import Path
from typing import Any

import numpy as np
import pytest

from halo import cli
from halo.config import Settings
from halo.services import check


class Voice:
    sample_rate = 22_050

    def __init__(self, *_: object) -> None: ...

    def synthesize(self, _: str) -> list[Any]:
        return [np.ones(22_050, np.int16)]


class Ear:
    heard = "What time is it?"

    def transcribe(self, samples: Any) -> str:
        assert abs(len(samples) - 16_000) <= 1 and samples.dtype == np.int16
        return self.heard


class NoOllama:
    def models(self) -> None: ...

    def program(self) -> None: ...


@pytest.fixture(autouse=True)
def parts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Ear:
    ear = Ear()
    monkeypatch.setenv("HALO_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(check, "KokoroTTS", Voice)
    monkeypatch.setattr(check, "load_stt", lambda *_: ear)
    monkeypatch.setattr(check, "Ollama", NoOllama)
    return ear


def test_what_is_not_downloaded_is_no_failure(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["check"]) == 0
    assert capsys.readouterr().out.count("not downloaded yet") == 2


@pytest.mark.parametrize("heard", ["What time is it?", "banana"])
def test_the_voice_has_to_be_understood(
    monkeypatch: pytest.MonkeyPatch, parts: Ear, heard: str
) -> None:
    monkeypatch.setattr(check, "missing_files", lambda *_: [])
    parts.heard = heard
    results = {result.name: result for result in check.run_checks(Settings())}
    assert results["Speech"].ok == (heard != "banana")
    assert not results["Hand tracking"].ok, "the files are not there"
    assert results["Saved keys"].ok


def test_the_installed_program_writes_a_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "IS_PACKAGED", True)
    assert cli.main(["check"]) == 0
    assert "Saved keys" in (tmp_path / "logs/check.txt").read_text("utf-8")
