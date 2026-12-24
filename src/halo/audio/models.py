"""Speech model files, pinned by revision and hash."""

import contextlib
import hashlib
import urllib.request
from collections.abc import Callable, Sequence
from http.client import HTTPException
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from halo.audio.interfaces import SpeechError

PARAKEET_DIR = "parakeet-tdt-0.6b-v3-int8"
SILERO_FILE = "silero_vad.onnx"
KOKORO_DIR = "kokoro-82m-v1.0"
_TIMEOUT_S = 30
_CHUNK = 1 << 20

_PARAKEET = "istupakov/parakeet-tdt-0.6b-v3-onnx/resolve/14bad591109f9512ad41f964d38c55b3c5d4a67e"
_SILERO = "istupakov/silero-vad-onnx/resolve/4eb445749f1adca3812a6a971e870c7d344d733d"
_KOKORO = "onnx-community/Kokoro-82M-v1.0-ONNX/resolve/1939ad2a8e416c0acfeecc08a694d14ef25f2231"


class ModelFile(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: str
    source: str
    size: int
    sha256: str

    @property
    def url(self) -> str:
        return f"https://huggingface.co/{self.source}"


MODEL_FILES = (
    ModelFile(
        path=f"{PARAKEET_DIR}/encoder-model.int8.onnx",
        source=f"{_PARAKEET}/encoder-model.int8.onnx",
        size=636_386_400,
        sha256="9aae7296cc0207f48dab8f983a8a359ec21cf7bdc224d0e70af1a817681cc441",
    ),
    ModelFile(
        path=f"{PARAKEET_DIR}/decoder_joint-model.int8.onnx",
        source=f"{_PARAKEET}/decoder_joint-model.int8.onnx",
        size=23_543_873,
        sha256="4a4a463225c6fb65618ce2d26b4a38e825a372a170b7dcbc1cd23a3e6d6dc5b0",
    ),
    ModelFile(
        path=f"{PARAKEET_DIR}/vocab.txt",
        source=f"{_PARAKEET}/vocab.txt",
        size=93_939,
        sha256="d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d",
    ),
    ModelFile(
        path=f"{PARAKEET_DIR}/config.json",
        source=f"{_PARAKEET}/config.json",
        size=221,
        sha256="eaab520009b972fb278a2ecdadb80661031aac7d14cda8b23b6a89eefe1ddd1c",
    ),
    ModelFile(
        path=SILERO_FILE,
        source=f"{_SILERO}/silero_vad.onnx",
        size=2_204_103,
        sha256="f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31",
    ),
    ModelFile(
        path=f"{KOKORO_DIR}/model.onnx",
        source=f"{_KOKORO}/onnx/model.onnx",
        size=325_532_232,
        sha256="8fbea51ea711f2af382e88c833d9e288c6dc82ce5e98421ea61c058ce21a34cb",
    ),
    ModelFile(
        path=f"{KOKORO_DIR}/tokenizer.json",
        source=f"{_KOKORO}/tokenizer.json",
        size=3_497,
        sha256="77a02c8e164413299b4b4c403b14f8e0e1c1b727db4d46a09d6327b861060a34",
    ),
    ModelFile(
        path=f"{KOKORO_DIR}/bm_daniel.bin",
        source=f"{_KOKORO}/voices/bm_daniel.bin",
        size=522_240,
        sha256="6b3194bbceffb746733cbc22c8f593dd44e401a71d53895a2dca891bc595a1e8",
    ),
    ModelFile(
        path=f"{KOKORO_DIR}/bm_fable.bin",
        source=f"{_KOKORO}/voices/bm_fable.bin",
        size=522_240,
        sha256="f889083196807b4adb15e9204252165f503b8d33d3982e681c52443c49d798f1",
    ),
    ModelFile(
        path=f"{KOKORO_DIR}/bm_george.bin",
        source=f"{_KOKORO}/voices/bm_george.bin",
        size=522_240,
        sha256="c4b235a4c1f2cd3b939fed08b899ce9385638b763f7b73a59616c4fc9bd6c9bc",
    ),
    ModelFile(
        path=f"{KOKORO_DIR}/bm_lewis.bin",
        source=f"{_KOKORO}/voices/bm_lewis.bin",
        size=522_240,
        sha256="b8f671cef828c30e66fdf0b0756a76bba58f6bb3398cbbf27058642acbcedb97",
    ),
)


def missing_files(models_dir: Path, files: Sequence[ModelFile] | None = None) -> list[ModelFile]:
    # Checked by size only: hashing 700 MB on every start would be slow.
    def is_present(file: ModelFile) -> bool:
        path = models_dir / file.path
        return path.is_file() and path.stat().st_size == file.size

    return [file for file in files or MODEL_FILES if not is_present(file)]


def remove_damaged(
    models_dir: Path,
    files: Sequence[ModelFile] | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> list[ModelFile]:
    """Compare every file with its hash, and delete those that differ so they load again."""
    damaged = []
    for file in files or MODEL_FILES:
        path = models_dir / file.path
        if cancelled():
            raise SpeechError("Stopped.")
        if not path.is_file():
            continue
        try:
            with path.open("rb") as content:
                digest = hashlib.file_digest(content, "sha256").hexdigest()
            if digest != file.sha256:
                path.unlink()
                damaged.append(file)
        except OSError as exc:
            raise SpeechError(f"Could not check {file.path}: {exc}") from exc
    return damaged


def require(models_dir: Path, *paths: str) -> None:
    missing = {file.path for file in missing_files(models_dir)}
    if any(name.startswith(path) for path in paths for name in missing):
        raise SpeechError(
            "The speech files are missing. Download them in Connections, Set-up, "
            "or with `halo setup-voice`."
        )


def download(file: ModelFile, models_dir: Path, progress: Callable[[int], None]) -> None:
    """Fetch one file, from where an earlier try ended. It gets its name once its hash is right."""
    target = models_dir / file.path
    partial = target.with_name(f"{target.name}.{file.sha256[:8]}.part")
    digest = hashlib.sha256()
    received = 0
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if partial.is_file() and partial.stat().st_size < file.size:
            with partial.open("rb") as earlier:
                while chunk := earlier.read(_CHUNK):
                    digest.update(chunk)
                    received += len(chunk)
        headers = {"Range": f"bytes={received}-"} if received else {}
        request = urllib.request.Request(file.url, headers=headers)  # noqa: S310
        with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as response:  # noqa: S310
            if received and response.status != 206:
                digest, received = hashlib.sha256(), 0
            with partial.open("ab" if received else "wb") as output:
                # Reading one byte past the expected size is enough to notice a wrong file.
                while chunk := response.read(min(_CHUNK, file.size + 1 - received)):
                    output.write(chunk)
                    digest.update(chunk)
                    received += len(chunk)
                    progress(received)
        if received < file.size:
            raise SpeechError(f"The download of {file.path} ended early. Try again to go on.")
        if received != file.size or digest.hexdigest() != file.sha256:
            # A virus scanner may still hold the file. The next download overwrites it.
            with contextlib.suppress(OSError):
                partial.unlink(missing_ok=True)
            raise SpeechError(f"{file.path} does not match its expected hash. Nothing was kept.")
        partial.replace(target)
    except (OSError, HTTPException) as exc:
        raise SpeechError(f"Could not download {file.path}: {exc}") from exc
