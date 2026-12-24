"""Windows calls for windows, keys and power. The rules for using them live in the tools."""

import ctypes
import os
import struct
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import PureWindowsPath

import numpy as np
import numpy.typing as npt

from halo.actions.text import one_line

_INPUT_MOUSE, _INPUT_KEYBOARD = 0, 1
_EXTENDED, _KEY_UP, _UNICODE = 0x1, 0x2, 0x4
_VK_PACKET = 0xE7
# Page up and down, end, home and the arrows, which share their codes with the number pad.
_NAVIGATION_KEYS = range(0x21, 0x29)
_MOVE, _ABSOLUTE, _WHOLE_DESKTOP, _WHEEL = 0x1, 0x8000, 0x4000, 0x800
_LEFT_BUTTON, _RIGHT_BUTTON = (0x2, 0x4), (0x8, 0x10)
_WHEEL_STEP = 120
_PER_MONITOR_AWARE_V2 = -4
# SHTDN_REASON_FLAG_PLANNED: Windows logs it as intended, not as a crash.
_PLANNED = 0x80000000
_MAX_TITLE = 200
_ANSWER_MS = 300
_HALO_MARK = "Halo.Window"


class _MouseInput(ctypes.Structure):
    _fields_ = (
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    )


class _KeyInput(ctypes.Structure):
    _fields_ = (
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    )


class _InputUnion(ctypes.Union):
    _fields_ = (("mi", _MouseInput), ("ki", _KeyInput))


class Input(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = (("type", wintypes.DWORD), ("u", _InputUnion))


class _Luid(ctypes.Structure):
    _fields_ = (("low", wintypes.DWORD), ("high", wintypes.LONG))


class _Privileges(ctypes.Structure):
    _fields_ = (("count", wintypes.DWORD), ("luid", _Luid), ("attributes", wintypes.DWORD))


# Private instances, so these signatures cannot clash with those of other libraries.
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

_EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [_EnumWindowsProc, wintypes.LPARAM]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, wintypes.LPDWORD]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetPropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.HANDLE]
user32.GetPropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
user32.GetPropW.restype = wintypes.HANDLE
user32.ExitWindowsEx.argtypes = [wintypes.UINT, wintypes.DWORD]
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.GetAsyncKeyState.restype = ctypes.c_short
for _name in ("IsWindowVisible", "IsIconic", "SetForegroundWindow"):
    getattr(user32, _name).argtypes = [wintypes.HWND]
user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
kernel32.GlobalSize.argtypes = [wintypes.HANDLE]
kernel32.GlobalSize.restype = ctypes.c_size_t
kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    wintypes.LPDWORD,
]
advapi32.OpenProcessToken.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.HANDLE),
]
advapi32.LookupPrivilegeValueW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    ctypes.POINTER(_Luid),
]
advapi32.AdjustTokenPrivileges.argtypes = [
    wintypes.HANDLE,
    wintypes.BOOL,
    ctypes.POINTER(_Privileges),
    wintypes.DWORD,
    ctypes.c_void_p,
    ctypes.c_void_p,
]
advapi32.GetTokenInformation.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.LPDWORD,
]
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.GetWindowRect.argtypes = [wintypes.HWND, wintypes.LPRECT]
user32.SendMessageTimeoutW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_size_t),
]
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC,
    ctypes.c_char_p,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wintypes.HANDLE,
    wintypes.DWORD,
]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
powrprof.SetSuspendState.argtypes = [wintypes.BOOLEAN] * 3
powrprof.SetSuspendState.restype = wintypes.BOOLEAN
dwmapi.DwmGetWindowAttribute.argtypes = [
    wintypes.HWND,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
]


def _error() -> OSError:
    return ctypes.WinError(ctypes.get_last_error())


def _text(function: object, window: int, size: int) -> str:
    buffer = ctypes.create_unicode_buffer(size)
    function(window, buffer, size)  # type: ignore[operator]
    # The cut can split an emoji, and a web page can put line breaks in its title.
    return one_line(buffer.value)


def _is_cloaked(window: int) -> bool:
    """Whether Windows hides it, such as a suspended Store app or one on another desktop."""
    cloaked = wintypes.DWORD()
    dwmapi.DwmGetWindowAttribute(window, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return bool(cloaked.value)


def mark_as_halo(window: int) -> None:
    """Hide a window from the tools of every Halo that runs, not only of this one."""
    user32.SetPropW(window, _HALO_MARK, 1)


def list_windows() -> list[int]:
    """Return the visible windows with a title, topmost first.

    Halo's own are left out, so that no tool can reach its approval card or settings.
    """
    found: list[int] = []

    def visit(window: int, _: int) -> bool:
        found.append(window)
        return True

    if not user32.EnumWindows(_EnumWindowsProc(visit), 0):
        raise _error()
    return [
        window
        for window in found
        if user32.IsWindowVisible(window)
        and _process_id(window) != os.getpid()
        and not user32.GetPropW(window, _HALO_MARK)
        and not _is_cloaked(window)
        and window_class(window) != "Progman"
        and window_title(window)
    ]


def window_title(window: int) -> str:
    return _text(user32.GetWindowTextW, window, _MAX_TITLE + 1)


def window_class(window: int) -> str:
    return _text(user32.GetClassNameW, window, 257)


def is_minimized(window: int) -> bool:
    return bool(user32.IsIconic(window))


def _process_id(window: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
    return pid.value


def window_app(window: int) -> str:
    """Return the file name of the window's program in lower case, or "" if it is not known."""
    # PROCESS_QUERY_LIMITED_INFORMATION
    process = kernel32.OpenProcess(0x1000, False, _process_id(window))
    if not process:
        return ""
    try:
        size = wintypes.DWORD(32768)
        path = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size)):
            return ""
        return PureWindowsPath(path.value).name.lower()
    finally:
        kernel32.CloseHandle(process)


def foreground_window() -> int | None:
    window: int | None = user32.GetForegroundWindow()
    return window


def active_window() -> int | None:
    """Return the window that the user works in, which is the one behind Halo if that has focus.

    Windows that always stay on top come last, because they can lie above it without being used.
    """
    windows = list_windows()
    front = foreground_window()
    if front in windows:
        return front
    usable = [window for window in windows if not is_minimized(window)]
    # GWL_EXSTYLE, WS_EX_TOPMOST
    normal = [window for window in usable if not user32.GetWindowLongW(window, -20) & 0x8]
    return next(iter(normal or usable), None)


def is_elevated(window: int) -> bool:
    """Whether its program runs as administrator. One that cannot be checked counts as such."""
    process = kernel32.OpenProcess(0x1000, False, _process_id(window))
    if not process:
        return True
    token = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(process, 0x8, ctypes.byref(token)):  # TOKEN_QUERY
            return True
        elevated, size = wintypes.DWORD(1), wintypes.DWORD()
        read = advapi32.GetTokenInformation(  # TokenElevation
            token, 20, ctypes.byref(elevated), ctypes.sizeof(elevated), ctypes.byref(size)
        )
        return not read or bool(elevated.value)
    finally:
        if token:
            kernel32.CloseHandle(token)
        kernel32.CloseHandle(process)


def use_physical_pixels() -> int | None:
    """Stop Windows from scaling screen positions for this thread. Returns what was set before."""
    before: int | None = user32.SetThreadDpiAwarenessContext(_PER_MONITOR_AWARE_V2)
    return before


@contextmanager
def physical_pixels() -> Iterator[None]:
    before = use_physical_pixels()
    try:
        yield
    finally:
        if before:
            user32.SetThreadDpiAwarenessContext(before)


def window_at(x: int, y: int) -> int | None:
    """Return the top-level window that a click at this place would reach."""
    with physical_pixels():
        window = user32.WindowFromPoint(wintypes.POINT(x, y))
        root: int | None = user32.GetAncestor(window, 2) if window else None  # GA_ROOT
        return root


def window_box(window: int) -> tuple[int, int, int, int]:
    """Return the left, top, right and bottom edge."""
    box = wintypes.RECT()
    with physical_pixels():
        if not user32.GetWindowRect(window, ctypes.byref(box)):
            raise _error()
    return box.left, box.top, box.right, box.bottom


def window_center(window: int) -> tuple[int, int]:
    left, top, right, bottom = window_box(window)
    return (left + right) // 2, (top + bottom) // 2


def window_picture(window: int) -> tuple[int, int, npt.NDArray[np.uint8]]:
    """Return the left and top edge of a window, and what it shows in shades of grey.

    The window draws itself, so nothing that covers it can get into the picture.
    """
    answer = ctypes.c_size_t()
    # WM_NULL, SMTO_ABORTIFHUNG: a program that hangs would block PrintWindow just as long.
    if not user32.SendMessageTimeoutW(window, 0, 0, 0, 2, _ANSWER_MS, ctypes.byref(answer)):
        raise OSError("the program does not answer")
    box = wintypes.RECT()
    with physical_pixels():
        if not user32.GetWindowRect(window, ctypes.byref(box)):
            raise _error()
        width, height = box.right - box.left, box.bottom - box.top
        if min(width, height) <= 0:
            raise OSError("the window has no size")
        screen = user32.GetDC(None)
        canvas = gdi32.CreateCompatibleDC(screen)
        # BITMAPINFOHEADER for 32 bits per pixel, with the top row first.
        info = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        pixels = ctypes.c_void_p()
        bitmap = gdi32.CreateDIBSection(canvas, info, 0, ctypes.byref(pixels), None, 0)
        try:
            if not bitmap:
                raise OSError("Windows gave no memory for the picture")
            before = gdi32.SelectObject(canvas, bitmap)
            # PW_RENDERFULLCONTENT, or a browser would stay black.
            drawn = user32.PrintWindow(window, canvas, 2)
            gdi32.GdiFlush()
            colors = np.frombuffer(ctypes.string_at(pixels, width * height * 4), np.uint8)
            gdi32.SelectObject(canvas, before)
        finally:
            gdi32.DeleteObject(bitmap)
            gdi32.DeleteDC(canvas)
            user32.ReleaseDC(None, screen)
    if not drawn:
        raise OSError("the window did not draw itself")
    grey = colors.reshape(height, width, 4)[:, :, :3].mean(axis=2)
    return box.left, box.top, grey.astype(np.uint8)


def maximize_window(window: int) -> None:
    if not user32.ShowWindowAsync(window, 3):  # SW_MAXIMIZE
        raise _error()


def focus_window(window: int) -> bool:
    if is_minimized(window):
        user32.ShowWindowAsync(window, 9)  # SW_RESTORE
    # Windows lets a program change the front window only if it caused the latest input. An empty
    # mouse move counts as input, but moves nothing and presses nothing.
    nothing = Input(type=_INPUT_MOUSE)
    user32.SendInput(1, ctypes.byref(nothing), ctypes.sizeof(Input))
    user32.SetForegroundWindow(window)
    deadline = time.perf_counter() + 1
    while time.perf_counter() < deadline:
        if foreground_window() == window and not is_minimized(window):
            return True
        time.sleep(0.02)
    return False


def minimize_window(window: int) -> None:
    if not user32.ShowWindowAsync(window, 6):  # SW_MINIMIZE
        raise _error()


def close_window(window: int) -> None:
    """Ask the window to close, as its X button does. It may refuse or ask to save first."""
    if not user32.PostMessageW(window, 0x0010, 0, 0):  # WM_CLOSE
        raise _error()


def _send(downs_and_ups: Sequence[tuple[int, int, int]]) -> None:
    """Insert key events given as (virtual key, scan code, flags) in one call.

    Each press travels with its release, so no key can stay down if Halo is stopped or crashes.
    """

    def insert(events: Sequence[tuple[int, int, int]]) -> int:
        batch = (Input * len(events))()
        for item, (key, scan, flags) in zip(batch, events, strict=True):
            item.type = _INPUT_KEYBOARD
            item.ki.wVk, item.ki.wScan, item.ki.dwFlags = key, scan, flags
        return int(user32.SendInput(len(events), batch, ctypes.sizeof(Input)))

    if insert(downs_and_ups) != len(downs_and_ups):
        error = _error()
        insert([event for event in downs_and_ups if event[2] & _KEY_UP])
        raise error


def type_character(character: str) -> None:
    units = character.encode("utf-16-le")
    _send(
        [
            (0, int.from_bytes(units[i : i + 2], "little"), flags)
            for i in range(0, len(units), 2)
            for flags in (_UNICODE, _UNICODE | _KEY_UP)
        ]
    )


def press_key(key: int) -> None:
    _send([(key, 0, _EXTENDED), (key, 0, _EXTENDED | _KEY_UP)])


def press_shortcut(keys: Sequence[int]) -> None:
    """Press the keys together, the last one last, and release them in the same call."""
    flags = [_EXTENDED if key in _NAVIGATION_KEYS else 0 for key in keys]
    downs = [(key, 0, flag) for key, flag in zip(keys, flags, strict=True)]
    _send(downs + [(key, 0, flag | _KEY_UP) for key, _, flag in reversed(downs)])


def _send_mouse(x: int, y: int, events: Sequence[tuple[int, int]]) -> None:
    """Move the pointer and insert events given as (flags, data), all in one call."""
    with physical_pixels():
        left, top, width, height = (user32.GetSystemMetrics(index) for index in range(76, 80))
        batch = (Input * (len(events) + 1))()
        # Windows counts the whole desktop as 65536 units. This aims at the middle of the pixel.
        batch[0].mi.dx = ((x - left) * 65536 + 32768) // width
        batch[0].mi.dy = ((y - top) * 65536 + 32768) // height
        batch[0].mi.dwFlags = _MOVE | _ABSOLUTE | _WHOLE_DESKTOP
        for index, (flags, data) in enumerate(events, start=1):
            batch[index].mi.dwFlags = flags
            batch[index].mi.mouseData = data & 0xFFFFFFFF
        if user32.SendInput(len(batch), batch, ctypes.sizeof(Input)) != len(batch):
            raise _error()


def click(x: int, y: int) -> None:
    """Click once with the main button, also when the user has swapped the buttons."""
    down, up = _RIGHT_BUTTON if user32.GetSystemMetrics(23) else _LEFT_BUTTON
    try:
        _send_mouse(x, y, [(down, 0), (up, 0)])
    except OSError:
        # The press may have been accepted without its release.
        release = Input(type=_INPUT_MOUSE)
        release.mi.dwFlags = up
        user32.SendInput(1, ctypes.byref(release), ctypes.sizeof(Input))
        raise


def scroll(x: int, y: int, steps: int) -> None:
    """Turn the mouse wheel over a place. A positive number scrolls up."""
    _send_mouse(x, y, [(_WHEEL, _WHEEL_STEP if steps > 0 else -_WHEEL_STEP)] * abs(steps))


def is_input_active() -> bool:
    """Whether a key or mouse button is down, or was pressed since the last call.

    Characters that Halo types do not count.
    """
    # Every key is read, because reading it also resets "pressed since the last call".
    states = [user32.GetAsyncKeyState(key) for key in range(1, 0xFF) if key != _VK_PACKET]
    return any(state & 0x8001 for state in states)


def pointer_position() -> tuple[int, int] | None:
    """Return None while Windows hides the pointer, such as on the lock screen."""
    point = wintypes.POINT()
    return (point.x, point.y) if user32.GetCursorPos(ctypes.byref(point)) else None


def is_pointer_in_corner() -> bool:
    position = pointer_position()
    if position is None:
        return False
    x, y = position
    width, height = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    return x in (0, width - 1) and y in (0, height - 1)


def lock() -> None:
    if not user32.LockWorkStation():
        raise _error()


def _set_shutdown_privilege(enabled: bool) -> None:
    """Sleep and shutdown need this privilege, which standard users get switched off."""
    token = wintypes.HANDLE()
    # TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x28, ctypes.byref(token)):
        raise _error()
    try:
        wanted = _Privileges(count=1, attributes=0x2 if enabled else 0)
        if not advapi32.LookupPrivilegeValueW(
            None, "SeShutdownPrivilege", ctypes.byref(wanted.luid)
        ):
            raise _error()
        adjusted = advapi32.AdjustTokenPrivileges(token, False, ctypes.byref(wanted), 0, None, None)
        # It also succeeds without changing anything, and says so only in the error code.
        if not adjusted or ctypes.get_last_error():
            raise _error()
    finally:
        kernel32.CloseHandle(token)


def sleep() -> None:
    """Suspend the PC. Returns once it has woken up."""
    _set_shutdown_privilege(True)
    try:
        if not powrprof.SetSuspendState(False, False, False):
            raise _error()
    finally:
        _set_shutdown_privilege(False)


def _end_session(flags: int) -> None:
    # Never forced, so that Windows lets programs with unsaved work ask the user first.
    _set_shutdown_privilege(True)
    try:
        if not user32.ExitWindowsEx(flags, _PLANNED):
            raise _error()
    finally:
        _set_shutdown_privilege(False)


def restart() -> None:
    _end_session(0x2)  # EWX_REBOOT


def shut_down() -> None:
    _end_session(0x8)  # EWX_POWEROFF


def _clipboard_number(clipboard_format: int) -> int | None:
    """Read a DWORD from the open clipboard."""
    memory = user32.GetClipboardData(clipboard_format)
    if not memory or kernel32.GlobalSize(memory) < ctypes.sizeof(wintypes.DWORD):
        return None
    address = kernel32.GlobalLock(memory)
    if not address:
        return None
    try:
        return wintypes.DWORD.from_address(address).value
    finally:
        kernel32.GlobalUnlock(memory)


def is_clipboard_private() -> bool:
    """Whether the program that filled the clipboard asked for it to be kept out of a history.

    Password managers do. Chromium browsers do it only for passwords, with a permission set to 0.
    """
    for mark in ("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore"):
        if user32.IsClipboardFormatAvailable(user32.RegisterClipboardFormatW(mark)):
            return True
    permissions = [
        number
        for name in ("CanIncludeInClipboardHistory", "CanUploadToCloudClipboard")
        if user32.IsClipboardFormatAvailable(number := user32.RegisterClipboardFormatW(name))
    ]
    if not permissions:
        return False
    if not user32.OpenClipboard(None):
        raise _error()
    try:
        # One that cannot be read counts as a refusal.
        return any(not _clipboard_number(permission) for permission in permissions)
    finally:
        user32.CloseClipboard()
