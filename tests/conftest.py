import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from jarvis.actions.windows import BatteryStatus, SystemStatus
from jarvis.config import Settings
from jarvis.safety.approval import ApprovalRequest

Rows = Callable[[], list[dict[str, Any]]]


class FakeBackend:
    def __init__(self) -> None:
        self.launched: list[str] = []
        self.launch_error: OSError | None = None
        self.battery: BatteryStatus | None = None

    def now(self) -> datetime:
        return datetime(2026, 12, 23, 14, 5, tzinfo=UTC)

    def system_status(self) -> SystemStatus:
        return SystemStatus(
            cpu_percent=12.4,
            memory_percent=40,
            memory_available_gb=18.52,
            disk_percent=69,
            disk_free_gb=72.9,
            battery=self.battery,
        )

    def launch(self, executable: str) -> None:
        if self.launch_error:
            raise self.launch_error
        self.launched.append(executable)


class FakeConsole:
    """Stands in for msvcrt, including the half of a special key that `kbhit` cannot see."""

    def __init__(self, keys: str = "", when_idle: Callable[[], None] = lambda: None) -> None:
        self.keys = list(keys)
        self.when_idle = when_idle
        self._half: str | None = None

    def kbhit(self) -> bool:
        if not self.keys:
            self.when_idle()
        return bool(self.keys)

    def getwch(self) -> str:
        if self._half is not None:
            char, self._half = self._half, None
            return char
        if not self.keys:
            pytest.fail("a real console would block here")
        char = self.keys.pop(0)
        if char in "\0\xe0" and self.keys:
            self._half = self.keys.pop(0)
        return char

    def ungetwch(self, char: str) -> None:
        if self._half is not None:
            raise OSError
        self._half = char


class FakeApprover:
    """Answers with a fixed value, or raises it if it is an exception."""

    def __init__(self, answer: Any = True) -> None:
        self.answer = answer
        self.requests: list[ApprovalRequest] = []

    def request(self, request: ApprovalRequest) -> bool:
        self.requests.append(request)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer  # type: ignore[no-any-return]


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep a developer's real key, .env and audit log out of every test."""
    for name in list(os.environ):
        if name.upper().startswith(("ANTHROPIC_", "JARVIS_")):
            monkeypatch.delenv(name)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data"))


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def audit_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "audit.jsonl"


@pytest.fixture
def audit_rows(audit_path: Path) -> Rows:
    def read() -> list[dict[str, Any]]:
        if not audit_path.exists():
            return []
        return [json.loads(line) for line in audit_path.read_text("ascii").splitlines()]

    return read
