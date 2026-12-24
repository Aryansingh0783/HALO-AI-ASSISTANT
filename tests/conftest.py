import gc
import json
import os
import socket
import subprocess
import sys
from collections.abc import Callable, Collection, Iterator
from datetime import datetime
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import Any

# Set before Qt is loaded, so that no test can open a real window.
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import mss
import pyperclip
import pytest
import sounddevice
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QApplication

from halo import config, credentials
from halo.actions import start_menu, uia, win32
from halo.actions.registry import ActionRegistry, ActionResult, ToolSpec
from halo.actions.uia import Control, FocusedField, Player, Reading
from halo.actions.windows import (
    BatteryStatus,
    InstalledApp,
    MediaKey,
    PlainKey,
    Shortcut,
    SystemStatus,
    Volume,
    WindowInfo,
    WindowsBackend,
)
from halo.audio import devices
from halo.config import Settings
from halo.safety.approval import ApprovalRequest
from halo.safety.audit import AuditLogger
from halo.safety.policy import SafetyPolicy
from halo.services import youtube
from halo.ui import settings_dialog

Rows = Callable[[], list[dict[str, Any]]]


NOTEPAD = WindowInfo(id=11, app="notepad.exe", title="Untitled - Notepad")
BROWSER = WindowInfo(id=22, app="chrome.exe", title="News - Google Chrome")
TERMINAL = WindowInfo(id=33, app="windowsterminal.exe", title="halo chat")
INCOGNITO = WindowInfo(
    id=44,
    app="chrome.exe",
    title="Secret plans - Google Chrome",
    accessible_name="Secret plans - Google Chrome (Incognito)",
)


class FakeBackend:
    """A PC in memory. `effects` lists everything that would have changed the real one."""

    def __init__(self) -> None:
        self.effects: list[tuple[object, ...]] = []
        self.open_windows = [TERMINAL, NOTEPAD, BROWSER]
        self.foreground: int | None = TERMINAL.id
        self.field: FocusedField | None = FocusedField(editable=True, password=False)
        self.typed = ""
        self.on_type: Callable[[], None] = lambda: None
        self.input_held = False
        # The parts of the screen that were looked at.
        self.pictures: list[int | str | None] = []
        self.on_picture: Callable[[], None] = lambda: None
        self.pointer_in_corner = False
        self.pointer: tuple[int, int] | None = (500, 500)
        self.refuses_focus = False
        self.refuses_to_close = False
        self.current_volume = Volume(percent=40, muted=False)
        self.clipboard = "copied text"
        self.clipboard_private = False
        self.launched: list[str] = []
        self.installed: list[InstalledApp] = []
        self.scans = 0
        self.launch_error: OSError | None = None
        self.battery: BatteryStatus | None = None
        # Stands for the window behind Halo when that differs from `foreground`.
        self.behind_halo: int | None = None
        self.elevated: set[int] = set()
        self.covered_by: int | None = None
        self.controls: list[Control] = []
        self.more_controls = False
        self.reads = 0
        self.quick_look = False
        self.looks = 0
        self.changed: bool | None = None
        self.on_read: Callable[[], None] = lambda: None
        self.read_error: OSError | None = None
        self.players: dict[int, Player] = {}
        self.player_buttons: dict[int, int] = {}
        self.can_press = True
        self.on_press: Callable[[], None] = lambda: None
        self.field_takes_text = True
        self.shown: list[set[str]] = []
        self.texts: list[Control] = []
        self.playing: bool | None = None

    def now(self) -> datetime:
        return datetime(2026, 12, 23, 14, 5).astimezone()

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
        self.effects.append(("launch", executable))

    def installed_apps(self) -> list[InstalledApp]:
        self.scans += 1
        return self.installed

    def open_installed(self, app_id: str) -> None:
        if self.launch_error:
            raise self.launch_error
        self.effects.append(("open installed", app_id))

    def show_when_open(self, programs: Collection[str]) -> None:
        self.shown.append(set(programs))

    def open_with_default_app(self, target: str) -> None:
        self.effects.append(("open", target))

    def volume(self) -> Volume:
        return self.current_volume

    def set_volume(self, percent: int) -> None:
        self.effects.append(("volume", percent))
        self.current_volume = Volume(percent=percent, muted=self.current_volume.muted)

    def set_muted(self, muted: bool) -> None:
        self.effects.append(("muted", muted))
        self.current_volume = Volume(percent=self.current_volume.percent, muted=muted)

    def is_playing(self) -> bool | None:
        return self.playing

    def press_media_key(self, key: MediaKey) -> None:
        self.effects.append(("media", key))

    def lock(self) -> None:
        self.effects.append(("lock",))

    def sleep(self) -> None:
        self.effects.append(("sleep",))

    def restart(self) -> None:
        self.effects.append(("restart",))

    def shut_down(self) -> None:
        self.effects.append(("shut down",))

    def screenshot(self, path: Path) -> None:
        self.effects.append(("screenshot", path))

    def picture(self, window: int | None, *, whole_screen: bool) -> bytes:
        self.pictures.append("screen" if whole_screen else window)
        self.on_picture()
        return b"a picture"

    def windows(self) -> list[WindowInfo]:
        return list(self.open_windows)

    def foreground_window(self) -> int | None:
        return self.foreground

    def focus_window(self, window: int) -> bool:
        self.effects.append(("focus", window))
        if not self.refuses_focus:
            self.foreground = window
        return not self.refuses_focus

    def minimize_window(self, window: int) -> None:
        self.effects.append(("minimize", window))

    def maximize_window(self, window: int) -> None:
        self.effects.append(("maximize", window))

    def close_window(self, window: int) -> None:
        self.effects.append(("close", window))
        if not self.refuses_to_close:
            self.open_windows = [w for w in self.open_windows if w.id != window]

    def focused_field(self) -> FocusedField | None:
        return self.field

    def is_input_active(self) -> bool:
        return self.input_held

    def is_pointer_in_corner(self) -> bool:
        return self.pointer_in_corner

    def pointer_position(self) -> tuple[int, int] | None:
        return self.pointer

    def type_character(self, character: str) -> None:
        self.effects.append(("type", character))
        self.typed += character
        self.on_type()

    def active_window(self) -> int | None:
        return self.behind_halo or self.foreground

    def is_elevated(self, window: int) -> bool:
        return window in self.elevated

    def window_center(self, window: int) -> tuple[int, int]:
        return 640, 360

    def window_at(self, x: int, y: int) -> int | None:
        return self.covered_by or self.foreground

    def read_player(self, window: int) -> Player | None:
        self.on_read()
        if self.read_error:
            raise self.read_error
        player = self.players.get(window)
        if player is None or player.button is None:
            return player
        # As with the real one, a new reading ends the last one.
        self.player_buttons[window] = self.player_buttons.get(window, 1000 * window) + 1
        button = player.button.model_copy(update={"handle": self.player_buttons[window]})
        return player.model_copy(update={"button": button})

    def read_controls(self, window: int, *, text: bool = False) -> Reading:
        self.reads += 1
        self.on_read()
        if self.read_error:
            raise self.read_error
        shown = self.controls + (self.texts if text else [])
        return Reading(controls=[c.model_copy() for c in shown], more=self.more_controls)

    def find_again(self, window: int, control: Control) -> Control | None:
        """Finds it only if a test says so, because a full reading must also work."""
        if not self.quick_look:
            return None
        self.looks += 1
        shown = [c for c in self.controls + self.texts if c.handle == control.handle]
        return shown[0].model_copy() if shown else None

    def has_changed(self, window: int, ignoring: Control | None = None) -> bool | None:
        return self.changed

    def press_control(self, control: Control) -> bool:
        if self.player_buttons and control.handle not in self.player_buttons.values():
            raise OSError("that control belongs to an earlier reading")
        if self.can_press:
            self.effects.append(("press", control.name))
            self.on_press()
        return self.can_press

    def set_control_text(self, control: Control, text: str) -> bool:
        self.effects.append(("fill", control.name, text))
        return self.field_takes_text

    def focus_control(self, control: Control) -> bool:
        self.effects.append(("cursor", control.name))
        return self.field_takes_text

    def click(self, x: int, y: int) -> None:
        self.effects.append(("click", x, y))
        self.on_press()

    def scroll(self, x: int, y: int, steps: int) -> None:
        self.effects.append(("scroll", x, y, steps))

    def press_shortcut(self, shortcut: Shortcut) -> None:
        self.effects.append(("shortcut", shortcut))

    def press_key(self, key: PlainKey) -> None:
        self.effects.append(("key", key))

    def is_clipboard_private(self) -> bool:
        return self.clipboard_private

    def read_clipboard(self) -> str:
        return self.clipboard

    def write_clipboard(self, text: str) -> None:
        self.effects.append(("copy", text))
        self.clipboard = text


class Untouchable:
    """Stands in for a Windows library that a test must not reach."""

    def __getattr__(self, name: str) -> Any:
        pytest.fail(f"a test reached the real Windows function {name}")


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


class FakeVault:
    """Stands in for Windows Credential Manager."""

    def __init__(self) -> None:
        self.passwords: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, user: str) -> str | None:
        return self.passwords.get((service, user))

    def set_password(self, service: str, user: str, password: str) -> None:
        self.passwords[service, user] = password

    def delete_password(self, service: str, user: str) -> None:
        del self.passwords[service, user]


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
        if name.upper().startswith(("ANTHROPIC_", "HALO_")):
            monkeypatch.delenv(name)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("HALO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(config, "SAVED_PATH", tmp_path / "settings.json")


@pytest.fixture
def opening_asks(isolated_settings: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Opening an app asks here, which makes it a simple example of an action that needs a yes."""
    monkeypatch.setenv("HALO_TOOL_OVERRIDES", '{"open_app": "ask"}')


@pytest.fixture(autouse=True)
def no_real_pc(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test that would reach the keyboard, windows, sound, screen, network or an app."""

    def refuse(*_: object, **__: object) -> Any:
        pytest.fail("a test reached the real PC")

    real_popen = subprocess.Popen

    def start_only_python(command: Any, *args: Any, **kwargs: Any) -> Any:
        return (real_popen if command[0] == sys.executable else refuse)(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", start_only_python)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(devices, "_refresh", lambda: None)
    for name in ("InputStream", "OutputStream", "RawInputStream", "RawOutputStream"):
        monkeypatch.setattr(sounddevice, name, refuse)
    monkeypatch.setattr(sounddevice, "query_devices", refuse)
    for library in ("user32", "kernel32", "advapi32", "powrprof", "dwmapi", "gdi32"):
        monkeypatch.setattr(win32, library, Untouchable())
    monkeypatch.setattr(win32, "mark_as_halo", lambda _: None)
    monkeypatch.setattr(uia, "_automation", refuse)
    monkeypatch.setattr(uia, "_connect", refuse)
    monkeypatch.setattr(os, "startfile", refuse)
    monkeypatch.setattr(pyperclip, "copy", refuse)
    monkeypatch.setattr(pyperclip, "paste", refuse)
    monkeypatch.setattr(mss, "MSS", refuse)
    monkeypatch.setattr(WindowsBackend, "_speakers", refuse)
    monkeypatch.setattr(WindowsBackend, "installed_apps", lambda _: [])
    monkeypatch.setattr(WindowsBackend, "show_when_open", lambda *_: None)
    monkeypatch.setattr(start_menu, "read_start_menu", refuse)
    monkeypatch.setattr(settings_dialog, "list_voices", lambda _: {})
    monkeypatch.setattr(youtube, "find_video", lambda *_: None)


@pytest.fixture(autouse=True)
def vault(monkeypatch: pytest.MonkeyPatch) -> FakeVault:
    vault = FakeVault()
    monkeypatch.setattr(credentials, "_vault", lambda: vault)
    return vault


@pytest.fixture(scope="session")
def qt() -> QApplication:
    # Both must happen before the application exists, or the web pages cannot load.
    if QApplication.instance() is None and find_spec("halo.ui.web.scheme"):
        QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        import_module("halo.ui.web.scheme").register_scheme()
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    return app


@pytest.fixture(autouse=True)
def collect_garbage_here(request: pytest.FixtureRequest) -> Iterator[None]:
    """As in the app: Qt objects of earlier tests must not die on a worker thread."""
    if "qt" not in request.fixturenames:
        yield
        return
    gc.disable()
    yield
    gc.collect()
    gc.enable()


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


@pytest.fixture
def run(audit_path: Path) -> Any:
    def execute(spec: ToolSpec[Any], **args: object) -> ActionResult:
        registry = ActionRegistry([spec], SafetyPolicy(), FakeApprover(), AuditLogger(audit_path))
        return registry.execute(spec.name, args, transcript="said", from_model=spec.for_model)

    return execute
