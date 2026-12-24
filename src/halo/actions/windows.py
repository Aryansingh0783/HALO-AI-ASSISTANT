"""Windows access used by tools, behind an interface that tests can fake."""

import os
import subprocess
import threading
import time
from _ctypes import COMError
from collections.abc import Collection
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import psutil
import pyperclip
from pydantic import BaseModel

from halo.actions import win32
from halo.actions.uia import (
    Control,
    FocusedField,
    Player,
    Reading,
    chromium_name,
    focused_field,
    screen_reader,
)
from halo.config import system_directory
from halo.safety.policy import Refusal

_SILENCE = 0.001
MediaKey = Literal["play_pause", "next", "previous", "stop"]
_MEDIA_KEYS: dict[MediaKey, int] = {
    "next": 0xB0,
    "previous": 0xB1,
    "stop": 0xB2,
    "play_pause": 0xB3,
}
Shortcut = Literal[
    "page_up",
    "page_down",
    "home",
    "end",
    "copy",
    "find",
    "undo",
    "redo",
    "escape",
    "new_tab",
    "next_tab",
    "previous_tab",
    "back",
    "forward",
    "refresh",
]
_SHIFT, _CTRL, _ALT = 0x10, 0x11, 0x12
_SHORTCUTS: dict[Shortcut, tuple[int, ...]] = {
    "page_up": (0x21,),
    "page_down": (0x22,),
    "home": (0x24,),
    "end": (0x23,),
    "copy": (_CTRL, ord("C")),
    "find": (_CTRL, ord("F")),
    "undo": (_CTRL, ord("Z")),
    "redo": (_CTRL, ord("Y")),
    "escape": (0x1B,),
    "new_tab": (_CTRL, ord("T")),
    "next_tab": (_CTRL, 0x09),
    "previous_tab": (_CTRL, _SHIFT, 0x09),
    "back": (_ALT, 0x25),
    "forward": (_ALT, 0x27),
    "refresh": (0x74,),
}
# Only for full control.
PlainKey = Literal["enter", "tab", "space", "up", "down", "left", "right", "select_all", "paste"]
_PLAIN_KEYS: dict[PlainKey, tuple[int, ...]] = {
    "enter": (0x0D,),
    "tab": (0x09,),
    "space": (0x20,),
    "up": (0x26,),
    "down": (0x28,),
    "left": (0x25,),
    "right": (0x27,),
    "select_all": (_CTRL, ord("A")),
    "paste": (_CTRL, ord("V")),
}
# Opera and Chrome mark a private window only in its name for screen readers, not in the title.
_CHROMIUM_CLASS = "Chrome_WidgetWin_1"

_GB = 1024**3
_APP_STARTS_S = 15.0
# The longer side in pixels. Enough to read normal text, and quick to look at.
_PICTURE_SIDE = 1600
# An app that runs already shows its window within this time.
_APP_ANSWERS_S = 1.0
_APP_POLL_S = 0.1


class BatteryStatus(BaseModel):
    percent: float
    plugged_in: bool | None


class SystemStatus(BaseModel):
    cpu_percent: float
    memory_percent: float
    memory_available_gb: float
    disk_percent: float
    disk_free_gb: float
    battery: BatteryStatus | None


class Volume(BaseModel):
    percent: int
    muted: bool


class WindowInfo(BaseModel):
    id: int
    app: str
    title: str
    window_class: str = ""
    # None if the window should have one but it could not be read.
    accessible_name: str | None = ""
    minimized: bool = False
    # With full control: no rule about which windows may be used applies to it.
    unlimited: bool = False


class InstalledApp(BaseModel):
    """An entry of the Start menu, which can also be a document or a web link."""

    name: str
    # What Windows calls it, for `open_installed`.
    id: str
    # The file or address that it opens, if Windows says so.
    target: str = ""
    # File names of its programs.
    programs: tuple[str, ...] = ()


class OSBackend(Protocol):
    """Methods raise OSError, or an error of the library they use, if Windows refuses."""

    def now(self) -> datetime: ...

    def system_status(self) -> SystemStatus: ...

    def launch(self, executable: str) -> None:
        """Start the program, or raise OSError."""

    def installed_apps(self) -> list[InstalledApp]:
        """Return what the Start menu lists, or raise OSError."""

    def open_installed(self, app_id: str) -> None:
        """Open an app by an id from `installed_apps`, or raise OSError."""

    def show_when_open(self, programs: Collection[str]) -> None:
        """Call this before opening an app. Its window then comes to the front once it is there."""

    def open_with_default_app(self, target: str) -> None:
        """Open a checked document path or web address."""

    def volume(self) -> Volume: ...

    def set_volume(self, percent: int) -> None: ...

    def set_muted(self, muted: bool) -> None: ...

    def is_playing(self) -> bool | None: ...

    def press_media_key(self, key: MediaKey) -> None: ...

    def lock(self) -> None: ...

    def sleep(self) -> None: ...

    def restart(self) -> None: ...

    def shut_down(self) -> None: ...

    def screenshot(self, path: Path) -> None:
        """Save all monitors as a new PNG file."""

    def picture(self, window: int | None, *, whole_screen: bool) -> bytes:
        """Return the window, or the whole monitor that it is on, as a PNG picture in memory."""

    def windows(self) -> list[WindowInfo]:
        """Return the visible windows, topmost first."""

    def foreground_window(self) -> int | None: ...

    def focus_window(self, window: int) -> bool:
        """Return whether the window is now in front."""

    def minimize_window(self, window: int) -> None: ...

    def maximize_window(self, window: int) -> None: ...

    def close_window(self, window: int) -> None:
        """Ask the window to close, without forcing it."""

    def focused_field(self) -> FocusedField | None:
        """Describe the control that would receive typed text, or None if that is not known."""

    def is_input_active(self) -> bool:
        """Whether a key or mouse button is down, or was pressed since the last call."""

    def is_pointer_in_corner(self) -> bool: ...

    def pointer_position(self) -> tuple[int, int] | None: ...

    def type_character(self, character: str) -> None:
        """Press and release in one step, so that no key can stay down."""

    def active_window(self) -> int | None:
        """Return the window the user works in, or the one behind Halo if Halo has the focus."""

    def is_elevated(self, window: int) -> bool:
        """Whether its program runs as administrator, or that cannot be checked."""

    def window_center(self, window: int) -> tuple[int, int]: ...

    def window_at(self, x: int, y: int) -> int | None:
        """Return the window that a click at this place would reach. Physical pixels."""

    def read_controls(self, window: int, *, text: bool = False) -> Reading:
        """Read the controls and, with `text`, also what else stands in the window."""

    def read_player(self, window: int) -> Player | None:
        """Look only for the player of a YouTube video or of Spotify."""

    def find_again(self, window: int, control: Control) -> Control | None:
        """Look only at this control of the last reading, which is quick. Returns None if it is not
        certain that it is still the same."""

    def has_changed(self, window: int, ignoring: Control | None = None) -> bool | None:
        """Whether the window looks different than when it was last read or looked at. Returns None
        if that cannot be told."""

    def press_control(self, control: Control) -> bool:
        """Press a control of the last reading. Returns False, having done nothing, if it has no
        way to be pressed without the mouse. After an OSError it may have been pressed."""

    def set_control_text(self, control: Control, text: str) -> bool:
        """Replace the text of a field. Returns whether it then holds exactly that."""

    def focus_control(self, control: Control) -> bool:
        """Put the cursor into a field. Returns whether it is there."""

    def click(self, x: int, y: int) -> None:
        """Move the pointer there and click once. Physical pixels."""

    def scroll(self, x: int, y: int, steps: int) -> None:
        """Turn the mouse wheel over a place. A positive number scrolls up."""

    def press_shortcut(self, shortcut: Shortcut) -> None: ...

    def press_key(self, key: PlainKey) -> None: ...

    def is_clipboard_private(self) -> bool: ...

    def read_clipboard(self) -> str: ...

    def write_clipboard(self, text: str) -> None: ...


def _windows_of(programs: Collection[str]) -> list[int]:
    return [w for w in win32.list_windows() if win32.window_app(w) in programs]


def _bring_up(programs: Collection[str], before: Collection[int]) -> None:
    """Bring the new window of an app to the front, or the one it had if none appears."""
    start = time.monotonic()
    while (waited := time.monotonic() - start) < _APP_STARTS_S:
        windows = _windows_of(programs)
        new = [w for w in windows if w not in before]
        if found := new or (windows if waited > _APP_ANSWERS_S else []):
            if win32.foreground_window() != found[0]:
                win32.focus_window(found[0])
            return
        time.sleep(_APP_POLL_S)


def _area(
    monitors: list[dict[str, int]], box: tuple[int, int, int, int] | None, *, whole_screen: bool
) -> dict[str, int]:
    """Return the part to take a picture of. A maximized window reaches a little over its edges."""

    def shared(monitor: dict[str, int]) -> dict[str, int]:
        left, top, right, bottom = box or (0, 0, 1, 1)
        x, y = max(left, monitor["left"]), max(top, monitor["top"])
        width = min(right, monitor["left"] + monitor["width"]) - x
        height = min(bottom, monitor["top"] + monitor["height"]) - y
        return {"left": x, "top": y, "width": max(0, width), "height": max(0, height)}

    monitor = max(monitors, key=lambda m: shared(m)["width"] * shared(m)["height"])
    if whole_screen:
        return {name: monitor[name] for name in ("left", "top", "width", "height")}
    part = shared(monitor)
    if box is None or min(part["width"], part["height"]) < 1:
        raise Refusal("no window is open that could be looked at")
    return part


class WindowsBackend:
    def now(self) -> datetime:
        return datetime.now().astimezone()

    def system_status(self) -> SystemStatus:
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(system_directory().anchor)
        battery = psutil.sensors_battery()
        return SystemStatus(
            # Without an interval, the first reading is a meaningless 0.
            cpu_percent=psutil.cpu_percent(interval=0.2),
            memory_percent=memory.percent,
            memory_available_gb=memory.available / _GB,
            disk_percent=disk.percent,
            disk_free_gb=disk.free / _GB,
            battery=battery
            and BatteryStatus(percent=battery.percent, plugged_in=battery.power_plugged),
        )

    def launch(self, executable: str) -> None:
        # Naming the executable explicitly prevents any PATH or current-directory search.
        subprocess.Popen(  # noqa: S603
            [executable],
            executable=executable,
            cwd=Path.home(),
            env={k: v for k, v in os.environ.items() if not k.upper().startswith("ANTHROPIC_")},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )

    def installed_apps(self) -> list[InstalledApp]:
        from halo.actions.start_menu import read_start_menu

        return read_start_menu()

    def open_installed(self, app_id: str) -> None:
        os.startfile(f"shell:AppsFolder\\{app_id}")  # noqa: S606

    def show_when_open(self, programs: Collection[str]) -> None:
        if programs:
            args = (programs, _windows_of(programs))
            threading.Thread(target=_bring_up, args=args, name="show app", daemon=True).start()

    def open_with_default_app(self, target: str) -> None:
        os.startfile(target)  # noqa: S606

    def _speakers(self) -> Any:
        # Loaded on first use, because these libraries slow down every start.
        from pycaw.utils import AudioUtilities

        return AudioUtilities.GetSpeakers().EndpointVolume

    def volume(self) -> Volume:
        speakers = self._speakers()
        return Volume(
            percent=round(speakers.GetMasterVolumeLevelScalar() * 100),
            muted=bool(speakers.GetMute()),
        )

    def set_volume(self, percent: int) -> None:
        self._speakers().SetMasterVolumeLevelScalar(percent / 100, None)

    def set_muted(self, muted: bool) -> None:
        self._speakers().SetMute(muted, None)

    def is_playing(self) -> bool | None:
        """Whether any sound plays, or None if Windows does not say."""
        from pycaw.api.endpointvolume import IAudioMeterInformation
        from pycaw.utils import AudioUtilities

        try:
            speakers: Any = AudioUtilities.GetSpeakers()
            meter = speakers._dev.Activate(IAudioMeterInformation._iid_, 23, None).QueryInterface(
                IAudioMeterInformation
            )
            for _ in range(8):
                if meter.GetPeakValue() > _SILENCE:
                    return True
                time.sleep(0.05)
        except (COMError, OSError, AttributeError):
            return None
        return False

    def press_media_key(self, key: MediaKey) -> None:
        win32.press_key(_MEDIA_KEYS[key])

    def lock(self) -> None:
        win32.lock()

    def sleep(self) -> None:
        win32.sleep()

    def restart(self) -> None:
        win32.restart()

    def shut_down(self) -> None:
        win32.shut_down()

    def screenshot(self, path: Path) -> None:
        import mss
        import mss.tools

        with mss.MSS() as screen:
            image = screen.grab(screen.monitors[0])
        png = mss.tools.to_png(image.rgb, image.size)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as file:
            file.write(png or b"")

    def picture(self, window: int | None, *, whole_screen: bool) -> bytes:
        import mss
        from PySide6.QtCore import QBuffer, QIODevice, Qt
        from PySide6.QtGui import QImage

        with win32.physical_pixels(), mss.MSS() as screen:
            box = win32.window_box(window) if window is not None else None
            area = _area(screen.monitors[1:], box, whole_screen=whole_screen)
            shot = screen.grab(area)
        width, height = shot.size
        image = QImage(bytes(shot.bgra), width, height, 4 * width, QImage.Format.Format_RGB32)
        if max(width, height) > _PICTURE_SIDE:
            image = image.scaled(
                _PICTURE_SIDE,
                _PICTURE_SIDE,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buffer, "PNG"):  # type: ignore[call-overload]
            raise OSError("the picture could not be made")
        return bytes(buffer.data().data())

    def windows(self) -> list[WindowInfo]:
        found = []
        for window in win32.list_windows():
            window_class = win32.window_class(window)
            found.append(
                WindowInfo(
                    id=window,
                    app=win32.window_app(window),
                    title=win32.window_title(window),
                    window_class=window_class,
                    accessible_name=(
                        chromium_name(window) if window_class == _CHROMIUM_CLASS else ""
                    ),
                    minimized=win32.is_minimized(window),
                )
            )
        return found

    def foreground_window(self) -> int | None:
        return win32.foreground_window()

    def focus_window(self, window: int) -> bool:
        return win32.focus_window(window)

    def minimize_window(self, window: int) -> None:
        win32.minimize_window(window)

    def maximize_window(self, window: int) -> None:
        win32.maximize_window(window)

    def close_window(self, window: int) -> None:
        win32.close_window(window)

    def focused_field(self) -> FocusedField | None:
        return focused_field()

    def is_input_active(self) -> bool:
        return win32.is_input_active()

    def is_pointer_in_corner(self) -> bool:
        return win32.is_pointer_in_corner()

    def pointer_position(self) -> tuple[int, int] | None:
        return win32.pointer_position()

    def type_character(self, character: str) -> None:
        win32.type_character(character)

    def active_window(self) -> int | None:
        return win32.active_window()

    def is_elevated(self, window: int) -> bool:
        return win32.is_elevated(window)

    def window_center(self, window: int) -> tuple[int, int]:
        return win32.window_center(window)

    def window_at(self, x: int, y: int) -> int | None:
        return win32.window_at(x, y)

    def read_controls(self, window: int, *, text: bool = False) -> Reading:
        return screen_reader.read(window, text=text)

    def read_player(self, window: int) -> Player | None:
        return screen_reader.read_player(window)

    def find_again(self, window: int, control: Control) -> Control | None:
        return screen_reader.find_again(window, control)

    def has_changed(self, window: int, ignoring: Control | None = None) -> bool | None:
        return screen_reader.has_changed(window, ignoring)

    def press_control(self, control: Control) -> bool:
        return screen_reader.press(control)

    def set_control_text(self, control: Control, text: str) -> bool:
        return screen_reader.set_text(control, text)

    def focus_control(self, control: Control) -> bool:
        return screen_reader.focus(control)

    def click(self, x: int, y: int) -> None:
        win32.click(x, y)

    def scroll(self, x: int, y: int, steps: int) -> None:
        win32.scroll(x, y, steps)

    def press_shortcut(self, shortcut: Shortcut) -> None:
        win32.press_shortcut(_SHORTCUTS[shortcut])

    def press_key(self, key: PlainKey) -> None:
        win32.press_shortcut(_PLAIN_KEYS[key])

    def is_clipboard_private(self) -> bool:
        return win32.is_clipboard_private()

    def read_clipboard(self) -> str:
        return str(pyperclip.paste())

    def write_clipboard(self, text: str) -> None:
        pyperclip.copy(text)
