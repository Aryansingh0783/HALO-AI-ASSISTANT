"""The keys that show the command bar from any program."""

import ctypes
from ctypes import wintypes

from PySide6.QtCore import (
    QAbstractNativeEventFilter,
    QByteArray,
    QCoreApplication,
    QObject,
    Signal,
)

_WM_HOTKEY = 0x0312
_ID = 0x4A56
_ALT, _CONTROL, _SHIFT, _NO_REPEAT = 0x1, 0x2, 0x4, 0x4000
_VK_SPACE = 0x20
_CHOICES = (
    ("Ctrl+Alt+Space", _CONTROL | _ALT),
    ("Alt+Shift+Space", _ALT | _SHIFT),
)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
_user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]


class _Messages(QAbstractNativeEventFilter):
    def __init__(self, shortcut: "GlobalShortcut") -> None:
        super().__init__()
        self._shortcut = shortcut

    def nativeEventFilter(  # noqa: N802
        self, kind: QByteArray | bytes | bytearray | memoryview, message: int
    ) -> object:
        if kind == b"windows_generic_MSG":
            received = wintypes.MSG.from_address(int(message))
            if received.message == _WM_HOTKEY and received.wParam == _ID:
                self._shortcut.pressed.emit()
                return True, 0
        return False, 0


class GlobalShortcut(QObject):
    """Windows sends the press to the thread that registered, so use this on the GUI thread."""

    pressed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.name = ""
        self._messages = _Messages(self)

    def register(self) -> str:
        """Take the first free choice and return its name, or "" if other programs have them all."""
        if self.name:
            return self.name
        for name, modifiers in _CHOICES:
            if _user32.RegisterHotKey(None, _ID, modifiers | _NO_REPEAT, _VK_SPACE):
                self.name = name
                application = QCoreApplication.instance()
                assert application is not None  # noqa: S101
                application.installNativeEventFilter(self._messages)
                break
        return self.name

    def close(self) -> None:
        if not self.name:
            return
        self.name = ""
        _user32.UnregisterHotKey(None, _ID)
        if application := QCoreApplication.instance():
            application.removeNativeEventFilter(self._messages)
