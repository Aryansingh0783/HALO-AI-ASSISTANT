import hashlib
import io
import sys
import urllib.request
from collections.abc import Iterator
from http.client import IncompleteRead
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from halo import cli
from halo.audio import kokoro, models, stt, vad
from halo.audio.interfaces import SpeechError
from halo.audio.kokoro import KokoroTTS
from halo.audio.models import MODEL_FILES, ModelFile, download, missing_files, remove_damaged
from halo.audio.stt import WHISPER_DIR, ParakeetSTT, WhisperSTT
from halo.audio.tts import speakable
from halo.audio.vad import SileroVAD
from tests.voice_fakes import load_wav

_BODY = b"model weights"


def _file(body: bytes = _BODY) -> ModelFile:
    return ModelFile(
        path="sub/m.onnx",
        source="org/repo/resolve/abc/m.onnx",
        size=len(body),
        sha256=hashlib.sha256(body).hexdigest(),
    )


class Reply(io.BytesIO):
    """What a server answers, from the byte that was asked for."""

    status = 200


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Serve _BODY for every URL and record the URLs."""
    urls: list[str] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> Reply:
        urls.append(request.full_url)
        return Reply(_BODY)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    yield urls


def test_every_model_is_pinned() -> None:
    for file in MODEL_FILES:
        assert file.url.startswith("https://huggingface.co/") and "/resolve/main/" not in file.url
        assert len(file.sha256) == 64


def test_a_verified_download_is_kept(served: list[str], tmp_path: Path) -> None:
    progress: list[int] = []
    download(_file(), tmp_path, progress.append)
    assert (tmp_path / "sub/m.onnx").read_bytes() == _BODY
    assert served == ["https://huggingface.co/org/repo/resolve/abc/m.onnx"]
    assert progress == [len(_BODY)]


@pytest.mark.parametrize("expected", [b"other weights", b"short"])
def test_a_wrong_download_is_not_kept(served: list[str], tmp_path: Path, expected: bytes) -> None:
    with pytest.raises(SpeechError, match="hash"):
        download(_file(expected), tmp_path, lambda _: None)
    assert not list((tmp_path / "sub").iterdir())


def test_a_failed_download_is_reported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fail(url: str, timeout: float) -> None:
        raise OSError("no route")

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    with pytest.raises(SpeechError, match="no route"):
        download(_file(), tmp_path, lambda _: None)


def test_a_connection_cut_mid_download_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class CutOff(Reply):
        def read(self, _: int | None = -1) -> bytes:
            raise IncompleteRead(b"")

    monkeypatch.setattr(urllib.request, "urlopen", lambda *_, **__: CutOff())
    with pytest.raises(SpeechError, match="Could not download"):
        download(_file(), tmp_path, lambda _: None)
    assert not (tmp_path / "sub/m.onnx").exists()


@pytest.mark.parametrize("resumes", [True, False])
def test_a_download_goes_on_where_it_ended(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, resumes: bool
) -> None:
    asked: list[str | None] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> Reply:
        asked.append(request.get_header("Range"))
        if len(asked) == 1:
            return Reply(_BODY[:5])
        reply = Reply(_BODY[5:] if resumes else _BODY)
        reply.status = 206 if resumes else 200
        return reply

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(SpeechError, match="ended early"):
        download(_file(), tmp_path, lambda _: None)
    assert missing_files(tmp_path, [_file()])
    download(_file(), tmp_path, lambda _: None)
    assert asked == [None, "bytes=5-"]
    assert [path.name for path in (tmp_path / "sub").iterdir()] == ["m.onnx"]
    assert (tmp_path / "sub/m.onnx").read_bytes() == _BODY


def test_only_damaged_files_are_removed(served: list[str], tmp_path: Path) -> None:
    whole, damaged = _file(), _file().model_copy(update={"path": "sub/other.onnx"})
    for file in (whole, damaged):
        download(file, tmp_path, lambda _: None)
    assert remove_damaged(tmp_path, [whole, damaged]) == []
    (tmp_path / damaged.path).write_bytes(_BODY[::-1])
    assert remove_damaged(tmp_path, [whole, damaged]) == [damaged]
    assert missing_files(tmp_path, [whole, damaged]) == [damaged]


def test_a_locked_partial_file_is_reported(served: list[str], tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    with (
        (tmp_path / f"sub/m.onnx.{_file().sha256[:8]}.part").open("wb"),
        pytest.raises(SpeechError, match="Could not download"),
    ):
        download(_file(), tmp_path, lambda _: None)
    assert not (tmp_path / "sub/m.onnx").exists()


def test_a_truncated_model_counts_as_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(models, "MODEL_FILES", (_file(),))
    path = tmp_path / "sub/m.onnx"
    assert missing_files(tmp_path)
    path.parent.mkdir()
    path.write_bytes(_BODY[:-1])
    assert missing_files(tmp_path)
    path.write_bytes(_BODY)
    assert not missing_files(tmp_path)


def _open_voice(folder: Path) -> KokoroTTS:
    return KokoroTTS(folder, "lewis")


@pytest.mark.parametrize("load", [ParakeetSTT, SileroVAD, _open_voice])
def test_missing_models_say_how_to_get_them(load: Any, tmp_path: Path) -> None:
    with pytest.raises(SpeechError, match="halo setup-voice"):
        load(tmp_path)


@pytest.mark.parametrize(
    ("load", "library"),
    [(ParakeetSTT, "onnx_asr"), (SileroVAD, "onnxruntime"), (_open_voice, "piper_tts")],
)
def test_a_library_that_cannot_load_is_a_speech_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, load: Any, library: str
) -> None:
    for module in (stt, vad, kokoro):
        monkeypatch.setattr(module, "require", lambda *_: None)
    monkeypatch.setitem(sys.modules, library, None)
    with pytest.raises(SpeechError, match="Could not load"):
        load(tmp_path)


@pytest.mark.parametrize("answer", ["n", "", "yep", EOFError(), KeyboardInterrupt()])
def test_setup_downloads_nothing_without_a_yes(
    served: list[str], capsys: pytest.CaptureFixture[str], answer: Any
) -> None:
    def read(prompt: str) -> str:
        if isinstance(answer, BaseException):
            raise answer
        return str(answer)

    assert cli._setup_voice(read) == 1
    assert served == []
    out = capsys.readouterr().out
    assert "636.4 MB  https://huggingface.co/istupakov/parakeet" in out


def test_setup_downloads_what_is_missing(
    monkeypatch: pytest.MonkeyPatch, served: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(models, "MODEL_FILES", (_file(),))
    assert cli._setup_voice(lambda _: "y") == 0
    assert cli._setup_voice(lambda _: pytest.fail("asked again")) == 0
    assert len(served) == 1 and "already" in capsys.readouterr().out


class FakeWhisper:
    def __init__(self, path: str, **options: Any) -> None:
        self.options = options
        self.calls: list[dict[str, Any]] = []

    def transcribe(self, audio: Any, **options: Any) -> tuple[Iterator[Any], None]:
        assert audio.dtype == np.float32 and np.abs(audio).max() <= 1
        self.calls.append(options)
        return iter([SimpleNamespace(text=" What time"), SimpleNamespace(text=" is it? ")]), None


def _put_whisper_files(models_dir: Path) -> None:
    (models_dir / WHISPER_DIR).mkdir()
    for name in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt"):
        (models_dir / WHISPER_DIR / name).touch()


def test_whisper_fallback_runs_offline_with_hotwords(tmp_path: Path) -> None:
    _put_whisper_files(tmp_path)
    module = SimpleNamespace(WhisperModel=FakeWhisper)
    stt = WhisperSTT(tmp_path, ["Halo", "notepad"], module)
    assert stt.transcribe(load_wav("what_time_is_it.wav")) == "What time is it?"
    assert stt._model.options["local_files_only"] is True
    assert stt._model.calls[0]["hotwords"] == "Halo, notepad"
    assert stt._model.calls[0]["language"] == "en"


def test_whisper_without_its_model_says_what_to_do(tmp_path: Path) -> None:
    with pytest.raises(SpeechError, match="faster-whisper-base.en"):
        WhisperSTT(tmp_path, [])


@pytest.mark.parametrize("name", ["model.bin", "tokenizer.json", "vocabulary.txt"])
def test_whisper_never_starts_with_a_file_missing(tmp_path: Path, name: str) -> None:
    """faster-whisper would download a missing tokenizer without asking."""
    _put_whisper_files(tmp_path)
    (tmp_path / WHISPER_DIR / name).unlink()
    module = SimpleNamespace(WhisperModel=lambda *_, **__: pytest.fail("loaded"))
    with pytest.raises(SpeechError, match=name):
        WhisperSTT(tmp_path, [], module)


def test_markup_is_not_spoken() -> None:
    assert (
        speakable("# Title\n**Done**, `open_app` _now_ [[h@]] in C#")
        == "Title Done, open app now h@ in C#"
    )
