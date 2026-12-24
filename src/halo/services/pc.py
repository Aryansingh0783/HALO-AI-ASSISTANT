"""What Halo needs of this PC: its hardware, Ollama, and starting with Windows."""

import json
import os
import shutil
import subprocess
import sys
import time
import winreg
from collections.abc import Callable
from pathlib import Path
from threading import Lock

import httpx2
import psutil
from pydantic import BaseModel, ValidationError

from halo.brain.interrupt import interruptible
from halo.brain.provider import LLMError, RequestCancelled, never_cancelled
from halo.config import IS_PACKAGED, is_cloud_name, is_model_name

_ADDRESS = "http://127.0.0.1:11434"
# Between two parts of a download, Ollama checks what it has, which takes a while for large files.
_TIMEOUT = httpx2.Timeout(300, connect=0.5)
_START_S = 20.0
_GPUS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_NAME = "Halo"
_GB = 1 << 30


class LocalModel(BaseModel):
    name: str
    size: int


LARGE = LocalModel(name="qwen3:8b", size=5_200_000_000)
SMALL = LocalModel(name="qwen3:4b", size=2_500_000_000)
VISION = LocalModel(name="qwen3-vl:4b-instruct", size=3_340_000_000)


class Hardware(BaseModel):
    memory_gb: int
    gpu: str
    gpu_memory_gb: float
    free_gb: int

    @property
    def model(self) -> LocalModel:
        """The largest model that answers quickly here."""
        return LARGE if self.gpu_memory_gb >= 7.5 else SMALL

    @property
    def advice(self) -> str:
        if self.gpu_memory_gb >= 7.5:
            return "This PC runs the local AI quickly."
        if self.gpu_memory_gb >= 3.5:
            return "This PC runs a smaller local AI, which makes more mistakes."
        return (
            "Without a graphics card with 4 GB or more, a local AI answers slowly. "
            "An online model in Execution is faster, but gets your requests."
        )


def _gpus() -> list[tuple[float, str]]:
    found = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _GPUS) as cards:
        for index in range(winreg.QueryInfoKey(cards)[0]):
            try:
                with winreg.OpenKey(cards, winreg.EnumKey(cards, index)) as card:
                    size, _ = winreg.QueryValueEx(card, "HardwareInformation.qwMemorySize")
                    name, _ = winreg.QueryValueEx(card, "DriverDesc")
                found.append((round(int(size) / _GB, 1), str(name)))
            except (OSError, TypeError, ValueError):
                # Entries that are not graphics cards, and some that nobody may read.
                continue
    return found


def read_hardware(folder: Path) -> Hardware:
    try:
        gpu_memory, gpu = max(_gpus(), default=(0.0, ""))
    except OSError:
        gpu_memory, gpu = 0.0, ""
    while not folder.exists():
        folder = folder.parent
    return Hardware(
        memory_gb=round(psutil.virtual_memory().total / _GB),
        gpu=gpu,
        gpu_memory_gb=gpu_memory,
        free_gb=shutil.disk_usage(folder).free // _GB,
    )


class _Progress(BaseModel):
    """One line of what Ollama says about a download."""

    status: str = ""
    digest: str = ""
    total: int = 0
    completed: int = 0
    error: str | None = None


class _Tag(BaseModel):
    name: str


class _Tags(BaseModel):
    models: list[_Tag] = []


class Ollama:
    """The program that runs the local AI. Halo starts it if it is installed but not running."""

    def __init__(self, transport: httpx2.BaseTransport | None = None) -> None:
        self._transport = transport
        self._started: subprocess.Popen[bytes] | None = None
        self._lock = Lock()
        self._closed = False

    def _connect(self) -> httpx2.Client:
        # A proxy or a redirect could carry the request off this PC.
        return httpx2.Client(
            base_url=_ADDRESS,
            timeout=_TIMEOUT,
            trust_env=False,
            follow_redirects=False,
            transport=self._transport,
        )

    def program(self) -> Path | None:
        # Not looked up by name, because Windows would also take one from the current folder.
        for variable, folder in (("LOCALAPPDATA", "Programs/Ollama"), ("ProgramFiles", "Ollama")):
            base = os.environ.get(variable)
            if base and (path := Path(base, folder, "ollama.exe")).is_file():
                return path
        return None

    def models(self) -> list[str] | None:
        """Return the installed models, or None if Ollama is not running."""
        try:
            with self._connect() as client:
                reply = client.get("/api/tags", timeout=5).raise_for_status()
            return [tag.name for tag in _Tags.model_validate_json(reply.content).models]
        except (httpx2.HTTPError, ValidationError):
            return None

    def start(self, cancelled: Callable[[], bool] = never_cancelled) -> bool:
        """Return whether it runs now."""
        if self.models() is not None:
            return True
        program = self.program()
        if program is None:
            return False
        with self._lock:
            if self._closed or cancelled():
                return False
            if self._started is None or self._started.poll() is not None:
                self._started = subprocess.Popen(  # noqa: S603
                    [str(program), "serve"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
        deadline = time.monotonic() + _START_S
        while time.monotonic() < deadline and not cancelled():
            if self.models() is not None:
                return True
            time.sleep(0.3)
        return False

    def pull(
        self,
        model: str,
        progress: Callable[[int, int], None],
        cancelled: Callable[[], bool] = never_cancelled,
    ) -> None:
        """Download a model. Ollama checks it, and goes on where an earlier download ended."""
        if not is_model_name(model) or is_cloud_name(model):
            raise ValueError("Choose a model that runs on this PC.")
        client = self._connect()
        parts: dict[str, tuple[int, int]] = {}

        def run() -> None:
            finished = False
            with client.stream("POST", "/api/pull", json={"model": model}) as reply:
                reply.raise_for_status()
                for line in reply.iter_lines():
                    if not line.strip():
                        continue
                    step = _Progress.model_validate_json(line)
                    if step.error:
                        raise LLMError(f"Ollama could not download {model}: {step.error[:200]}")
                    if step.digest and step.total:
                        parts[step.digest] = step.completed, step.total
                        done, total = map(sum, zip(*parts.values(), strict=True))
                        progress(done, total)
                    finished = step.status == "success"
            if not finished:
                raise LLMError("The download ended early. Press Download to go on.")

        try:
            interruptible(run, cancelled)
        except RequestCancelled:
            raise
        except (httpx2.HTTPError, ValidationError, json.JSONDecodeError) as exc:
            raise LLMError(
                f"The download of {model} stopped ({type(exc).__name__}). Press Download to go on."
            ) from exc
        finally:
            client.close()

    def close(self) -> None:
        """End it if Halo started it."""
        with self._lock:
            self._closed = True
            started, self._started = self._started, None
        if started is None or started.poll() is not None:
            return
        try:
            helpers = psutil.Process(started.pid).children(recursive=True)
        except psutil.Error:
            helpers = []
        started.terminate()
        for helper in helpers:
            try:
                helper.terminate()
            except psutil.Error:
                continue


def autostart_command() -> str | None:
    """Return what Windows would run, or None for a copy that is not installed."""
    return f'"{sys.executable}" ui --hidden' if IS_PACKAGED else None


def starts_with_windows() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN) as key:
            return bool(winreg.QueryValueEx(key, _RUN_NAME)[0] == autostart_command())
    except OSError:
        return False


def start_with_windows(on: bool) -> None:
    command = autostart_command()
    if command is None:
        raise ValueError("Only the installed Halo can start with Windows.")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN) as key:
        if on:
            winreg.SetValueEx(key, _RUN_NAME, 0, winreg.REG_SZ, command)
        elif starts_with_windows():
            winreg.DeleteValue(key, _RUN_NAME)
