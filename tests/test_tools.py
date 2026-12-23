import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest

from jarvis.actions.apps import AppList, open_app_spec
from jarvis.actions.registry import ActionRegistry, ActionResult, ToolSpec
from jarvis.actions.system import get_system_status_spec, get_time_spec
from jarvis.actions.windows import BatteryStatus, WindowsBackend
from jarvis.safety.audit import AuditLogger
from jarvis.safety.policy import SafetyPolicy
from tests.conftest import FakeApprover, FakeBackend

APPS = {"notepad": r"C:\Windows\System32\notepad.exe"}


def _run(spec: ToolSpec[Any], args: object, audit_path: Path) -> ActionResult:
    registry = ActionRegistry([spec], SafetyPolicy(), FakeApprover(), AuditLogger(audit_path))
    return registry.execute(spec.name, args, transcript="said")


def test_get_time(backend: FakeBackend, audit_path: Path) -> None:
    result = _run(get_time_spec(backend), {}, audit_path)
    assert result == ActionResult(ok=True, message="Wednesday 23 December 2026, 14:05")


@pytest.mark.parametrize(
    ("battery", "expected"),
    [
        (None, "No battery detected."),
        (BatteryStatus(percent=80, plugged_in=True), "Battery 80%, plugged in."),
        (BatteryStatus(percent=8, plugged_in=False), "Battery 8%, on battery power."),
        (BatteryStatus(percent=50, plugged_in=None), "Battery 50%."),
    ],
)
def test_system_status(
    backend: FakeBackend, audit_path: Path, battery: BatteryStatus | None, expected: str
) -> None:
    backend.battery = battery
    message = _run(get_system_status_spec(backend), {}, audit_path).message
    assert message == (
        "CPU 12% busy. Memory 40% used, 18.5 GB available. "
        f"System disk 69% used, 72.9 GB free. {expected}"
    )


def test_open_app_launches_only_the_configured_path(backend: FakeBackend, audit_path: Path) -> None:
    result = _run(
        open_app_spec(backend, AppList(backend, APPS)), {"name": "  NotePad "}, audit_path
    )
    assert result.ok and result.message == "Opening notepad."
    assert backend.launched == [APPS["notepad"]]


@pytest.mark.parametrize(
    "args",
    [
        {"name": "calc"},
        {"name": r"C:\evil.exe"},
        {"name": "notepad.exe & calc"},
        {"name": "notepad", "arguments": "secret.txt"},
        {"name": "notepad" + " " * 100},
    ],
)
def test_open_app_rejects_anything_else(
    backend: FakeBackend, audit_path: Path, args: dict[str, str]
) -> None:
    assert not _run(open_app_spec(backend, AppList(backend, APPS)), args, audit_path).ok
    assert not backend.launched


@pytest.mark.parametrize("winerror", [2, 740])
def test_open_app_reports_a_failed_launch(
    backend: FakeBackend, audit_path: Path, winerror: int
) -> None:
    backend.launch_error = OSError(0, "private detail", None, winerror)
    result = _run(open_app_spec(backend, AppList(backend, APPS)), {"name": "notepad"}, audit_path)
    assert not result.ok
    assert result.message == f"Windows could not start notepad (error {winerror})."


def test_an_installed_app_is_opened_by_its_id(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(os, "startfile", opened.append)
    WindowsBackend().open_installed("Some.App!Main")
    assert opened == [r"shell:AppsFolder\Some.App!Main"]


def test_launch_is_shell_free_and_detached(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-private")
    WindowsBackend().launch(APPS["notepad"])
    ((args, kwargs),) = calls
    assert args == [APPS["notepad"]] and kwargs["executable"] == APPS["notepad"]
    assert "shell" not in kwargs
    assert kwargs["creationflags"] & subprocess.DETACHED_PROCESS
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
    assert "ANTHROPIC_API_KEY" not in kwargs["env"]


@pytest.mark.parametrize("battery", [None, SimpleNamespace(percent=55, power_plugged=True)])
def test_windows_status_reads_psutil(monkeypatch: pytest.MonkeyPatch, battery: Any) -> None:
    gb = 1024**3
    monkeypatch.setattr(psutil, "cpu_percent", lambda interval: 10.0)
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(percent=40.0, available=2 * gb)
    )
    monkeypatch.setattr(
        psutil, "disk_usage", lambda path: SimpleNamespace(percent=69.0, free=3 * gb)
    )
    monkeypatch.setattr(psutil, "sensors_battery", lambda: battery)
    status = WindowsBackend().system_status()
    assert (status.memory_available_gb, status.disk_free_gb) == (2, 3)
    assert status.battery == (battery and BatteryStatus(percent=55, plugged_in=True))


def test_windows_clock_has_a_time_zone() -> None:
    assert WindowsBackend().now().tzinfo is not None
