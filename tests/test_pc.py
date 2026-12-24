"""What Halo needs of the PC, without touching the real one."""

import json
import subprocess
import sys
import winreg
from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import Any

import httpx2
import pytest

from halo.brain.provider import LLMError, RequestCancelled
from halo.services import pc


def _ollama(answer: Callable[[httpx2.Request], httpx2.Response]) -> pc.Ollama:
    return pc.Ollama(httpx2.MockTransport(answer))


def _lines(*steps: dict[str, Any]) -> httpx2.Response:
    return httpx2.Response(200, content="\n".join(json.dumps(step) for step in steps))


@pytest.mark.parametrize(
    ("gpu", "memory", "model"),
    [(12.0, 32, "qwen3:8b"), (7.6, 16, "qwen3:8b"), (6.0, 32, "qwen3:4b"), (0.0, 8, "qwen3:4b")],
)
def test_the_model_fits_the_graphics_card(gpu: float, memory: int, model: str) -> None:
    hardware = pc.Hardware(memory_gb=memory, gpu="card", gpu_memory_gb=gpu, free_gb=100)
    assert hardware.model.name == model
    assert ("slowly" in hardware.advice) == (gpu < 3.5)


def test_the_hardware_is_read_without_a_graphics_card(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fail() -> Any:
        raise OSError

    monkeypatch.setattr(pc, "_gpus", fail)
    hardware = pc.read_hardware(tmp_path / "not/there/yet")
    assert hardware.gpu == "" and hardware.memory_gb > 0 and hardware.free_gb >= 0


def test_the_models_are_listed_or_ollama_is_off() -> None:
    def refuse(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("off")

    listed = _ollama(lambda _: httpx2.Response(200, json={"models": [{"name": "qwen3:8b"}]}))
    assert listed.models() == ["qwen3:8b"]
    assert _ollama(refuse).models() is None
    assert _ollama(lambda _: httpx2.Response(200, text="hello")).models() is None


def test_a_download_reports_all_its_parts() -> None:
    asked: list[Any] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        asked.append((request.url.host, request.url.path, json.loads(request.content)))
        return _lines(
            {"status": "pulling manifest"},
            {"status": "pulling a", "digest": "a", "total": 10, "completed": 4},
            {"status": "pulling b", "digest": "b", "total": 90},
            {"status": "pulling b", "digest": "b", "total": 90, "completed": 90},
            {"status": "success"},
        )

    moves: list[tuple[int, int]] = []
    _ollama(answer).pull("qwen3:4b", lambda *move: moves.append(move))
    assert asked == [("127.0.0.1", "/api/pull", {"model": "qwen3:4b"})]
    assert moves == [(4, 10), (4, 100), (94, 100)]


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (_lines({"status": "pulling"}), "ended early"),
        (_lines({"error": "no such model"}), "no such model"),
        (httpx2.Response(500), "stopped"),
        (httpx2.Response(200, text="<html>"), "stopped"),
    ],
)
def test_a_failed_download_is_explained(reply: httpx2.Response, message: str) -> None:
    with pytest.raises(LLMError, match=message):
        _ollama(lambda _: reply).pull("qwen3:4b", lambda *_: None)


@pytest.mark.parametrize("model", ["", "qwen3 --all", "gpt-oss:120b-cloud"])
def test_only_a_local_model_is_downloaded(model: str) -> None:
    with pytest.raises(ValueError, match="runs on this PC"):
        _ollama(lambda _: pytest.fail("asked")).pull(model, lambda *_: None)


def test_a_cancelled_download_ends() -> None:
    released = Event()

    def answer(_: httpx2.Request) -> httpx2.Response:
        released.wait(5)
        return _lines({"status": "success"})

    with pytest.raises(RequestCancelled):
        _ollama(answer).pull("qwen3:4b", lambda *_: None, lambda: True)
    released.set()


def test_ollama_is_only_started_from_its_own_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started: list[list[str]] = []
    running = False

    class Process:
        pid = 0

        def __init__(self, command: list[str], **_: object) -> None:
            nonlocal running
            started.append(command)
            running = True

        def poll(self) -> int:
            return 0

    def answer(_: httpx2.Request) -> httpx2.Response:
        if not running:
            raise httpx2.ConnectError("off")
        return httpx2.Response(200, json={"models": []})

    monkeypatch.setattr(subprocess, "Popen", Process)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "none"))
    ollama = _ollama(answer)
    assert not ollama.start() and started == []
    program = tmp_path / "Programs/Ollama/ollama.exe"
    program.parent.mkdir(parents=True)
    program.touch()
    assert ollama.start() and ollama.start()
    assert started == [[str(program), "serve"]]
    ollama.close()


class FakeRegistry:
    """The Run key of the user."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.values: dict[str, str] = {}
        for name in ("OpenKey", "CreateKey"):
            monkeypatch.setattr(winreg, name, lambda *_: self)
        monkeypatch.setattr(winreg, "QueryValueEx", self.read)
        monkeypatch.setattr(winreg, "SetValueEx", self.write)
        monkeypatch.setattr(winreg, "DeleteValue", lambda _, name: self.values.pop(name))

    def __enter__(self) -> "FakeRegistry":
        return self

    def __exit__(self, *_: object) -> None: ...

    def read(self, _: object, name: str) -> tuple[str, int]:
        if name not in self.values:
            raise FileNotFoundError
        return self.values[name], winreg.REG_SZ

    def write(self, _key: object, name: str, _reserved: int, _kind: int, value: str) -> None:
        self.values[name] = value


def test_only_the_installed_halo_starts_with_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = FakeRegistry(monkeypatch)
    with pytest.raises(ValueError, match="installed"):
        pc.start_with_windows(True)
    assert not pc.starts_with_windows()
    monkeypatch.setattr(pc, "IS_PACKAGED", True)
    pc.start_with_windows(True)
    assert registry.values == {"Halo": f'"{sys.executable}" ui --hidden'}
    assert pc.starts_with_windows()
    pc.start_with_windows(False)
    pc.start_with_windows(False)
    assert registry.values == {}


def test_the_entry_of_another_copy_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = FakeRegistry(monkeypatch)
    monkeypatch.setattr(pc, "IS_PACKAGED", True)
    registry.values["Halo"] = '"D:\\other\\Halo.exe" ui --hidden'
    assert not pc.starts_with_windows()
    pc.start_with_windows(False)
    assert "Halo" in registry.values


def test_one_server_is_started_and_none_after_the_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started: list[object] = []

    class Process:
        def __init__(self, command: list[str], **_: object) -> None:
            started.append(command)

        def poll(self) -> None:
            return None

    def off(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("off")

    monkeypatch.setattr(subprocess, "Popen", Process)
    ollama = _ollama(off)
    monkeypatch.setattr(ollama, "program", lambda: tmp_path / "ollama.exe")
    asked = iter([False, True, True, False, True, True])
    ollama.start(lambda: next(asked, True))
    ollama.start(lambda: next(asked, True))
    assert len(started) == 1
    ollama._started = None
    ollama.close()
    assert not ollama.start()
    assert len(started) == 1
