"""The Windows calls themselves, against a stand-in for user32 that records key events."""

import ctypes
import os
from _ctypes import COMError
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import mss
import pytest

from jarvis.actions import uia, win32, windows
from jarvis.actions.uia import FocusedField
from jarvis.actions.windows import Volume, WindowInfo, WindowsBackend

KEY_UP, UNICODE = 0x2, 0x4
# Kept from before the fixtures replace it in every test.
mark_as_jarvis = win32.mark_as_jarvis


class FakeUser32:
    def __init__(self) -> None:
        self.batches: list[list[tuple[int, int, int]]] = []
        self.accepts = 100
        self.on_send: Callable[[], None] = lambda: None
        self.held: set[int] = set()
        self.tapped: set[int] = set()
        self.clipboard_open = False
        self.pointer = (500, 500)
        self.front = 1
        self.minimized = False
        self.posted: list[tuple[int, ...]] = []
        self.succeeds = True

    def SendInput(self, count: int, batch: Any, size: int) -> int:  # noqa: N802
        assert size == ctypes.sizeof(win32.Input)
        if not hasattr(batch, "_length_"):
            return 1  # The empty mouse move.
        events = [(item.ki.wVk, item.ki.wScan, item.ki.dwFlags) for item in batch]
        assert len(events) == count
        accepted, self.accepts = min(count, self.accepts), 100
        self.batches.append(events[:accepted])
        self.on_send()
        return accepted

    def GetAsyncKeyState(self, key: int) -> int:  # noqa: N802
        return -0x8000 if key in self.held else int(key in self.tapped)

    def GetCursorPos(self, point: Any) -> bool:  # noqa: N802
        point._obj.x, point._obj.y = self.pointer
        return True

    def GetSystemMetrics(self, index: int) -> int:  # noqa: N802
        return (1920, 1080)[index]

    def IsIconic(self, window: int) -> bool:  # noqa: N802
        return self.minimized

    def ShowWindowAsync(self, window: int, command: int) -> bool:  # noqa: N802
        self.minimized = command == 6
        return self.succeeds

    def SetForegroundWindow(self, window: int) -> bool:  # noqa: N802
        if self.succeeds:
            self.front = window
        return self.succeeds

    def GetForegroundWindow(self) -> int:  # noqa: N802
        return self.front

    def PostMessageW(self, *message: int) -> bool:  # noqa: N802
        self.posted.append(message)
        return self.succeeds

    def LockWorkStation(self) -> bool:  # noqa: N802
        return self.succeeds

    def RegisterClipboardFormatW(self, name: str) -> int:  # noqa: N802
        return len(name)

    def IsClipboardFormatAvailable(self, number: int) -> bool:  # noqa: N802
        return number in self.held

    def OpenClipboard(self, _: None) -> bool:  # noqa: N802
        self.clipboard_open = self.succeeds
        return self.succeeds

    def CloseClipboard(self) -> None:  # noqa: N802
        self.clipboard_open = False

    def GetClipboardData(self, number: int) -> int:  # noqa: N802
        assert self.clipboard_open
        return number

    def still_down(self) -> set[tuple[int, int]]:
        down: set[tuple[int, int]] = set()
        for key, scan, flags in (event for batch in self.batches for event in batch):
            if flags & KEY_UP:
                down.discard((key, scan))
            else:
                down.add((key, scan))
        return down


@pytest.fixture
def user32(monkeypatch: pytest.MonkeyPatch) -> FakeUser32:
    fake = FakeUser32()
    monkeypatch.setattr(win32, "user32", fake)
    return fake


def test_input_structure_matches_windows() -> None:
    assert ctypes.sizeof(win32.Input) == 40


def test_a_character_is_pressed_and_released_in_one_call(user32: FakeUser32) -> None:
    win32.type_character("é")
    win32.type_character("👋")
    assert user32.batches == [
        [(0, 0xE9, UNICODE), (0, 0xE9, UNICODE | KEY_UP)],
        [
            (0, 0xD83D, UNICODE),
            (0, 0xD83D, UNICODE | KEY_UP),
            (0, 0xDC4B, UNICODE),
            (0, 0xDC4B, UNICODE | KEY_UP),
        ],
    ]


@pytest.mark.parametrize("key", windows._MEDIA_KEYS)
def test_a_media_key_is_released(user32: FakeUser32, key: windows.MediaKey) -> None:
    WindowsBackend().press_media_key(key)
    assert len(user32.batches) == 1 and not user32.still_down()


@pytest.mark.parametrize("accepted", [0, 1, 2, 3])
def test_a_half_accepted_press_is_still_released(user32: FakeUser32, accepted: int) -> None:
    user32.accepts = accepted
    with pytest.raises(OSError):
        win32.type_character("👋")
    assert not user32.still_down()


def test_ctrl_c_while_typing_leaves_no_key_down(user32: FakeUser32) -> None:
    def interrupt() -> None:
        raise KeyboardInterrupt

    user32.on_send = interrupt
    with pytest.raises(KeyboardInterrupt):
        win32.type_character("a")
    assert not user32.still_down()


@pytest.mark.parametrize(("held", "expected"), [(set(), False), ({0x0D}, True), ({1}, True)])
def test_held_input(user32: FakeUser32, held: set[int], expected: bool) -> None:
    user32.held = held | {0xE7}  # The stand-in key for characters that Jarvis types.
    assert win32.is_input_active() is expected


def test_a_quick_key_press_counts(user32: FakeUser32) -> None:
    user32.tapped = {0x1B}
    assert win32.is_input_active()


@pytest.mark.parametrize(
    ("pointer", "expected"),
    [((0, 0), True), ((1919, 1079), True), ((0, 500), False), ((-1920, 0), False)],
)
def test_pointer_in_corner(user32: FakeUser32, pointer: tuple[int, int], expected: bool) -> None:
    user32.pointer = pointer
    assert win32.is_pointer_in_corner() is expected


def test_focus_restores_and_verifies(user32: FakeUser32, monkeypatch: pytest.MonkeyPatch) -> None:
    user32.minimized = True
    assert win32.focus_window(7) and user32.front == 7 and not user32.minimized
    user32.succeeds = False
    times = iter([0.0, 0.5, 2.0])
    monkeypatch.setattr(win32, "time", SimpleNamespace(perf_counter=lambda: next(times), sleep=id))
    assert not win32.focus_window(8)


def test_close_and_minimize(user32: FakeUser32) -> None:
    win32.close_window(7)
    win32.minimize_window(7)
    assert user32.posted == [(7, 0x10, 0, 0)] and user32.minimized


@pytest.mark.parametrize("action", [win32.lock, lambda: win32.close_window(7)])
def test_a_refusal_by_windows_raises(user32: FakeUser32, action: Callable[[], None]) -> None:
    user32.succeeds = False
    with pytest.raises(OSError):
        action()


@pytest.mark.parametrize(
    ("mark", "value", "private"),
    [
        ("ExcludeClipboardContentFromMonitorProcessing", None, True),
        ("Clipboard Viewer Ignore", None, True),
        ("CanIncludeInClipboardHistory", 0, True),
        ("CanUploadToCloudClipboard", 0, True),
        ("CanUploadToCloudClipboard", None, True),
        ("CanIncludeInClipboardHistory", 1, False),
        ("HTML Format", None, False),
    ],
)
def test_private_clipboard_marks(
    user32: FakeUser32, monkeypatch: pytest.MonkeyPatch, mark: str, value: int | None, private: bool
) -> None:
    number = ctypes.c_uint32(value or 0)
    memory = SimpleNamespace(
        GlobalSize=lambda _: 0 if value is None else 4,
        GlobalLock=lambda _: ctypes.addressof(number),
        GlobalUnlock=lambda _: True,
    )
    monkeypatch.setattr(win32, "kernel32", memory)
    user32.held = {len(mark)}
    assert win32.is_clipboard_private() is private
    assert user32.clipboard_open is False


def test_one_refused_clipboard_permission_is_enough(
    user32: FakeUser32, monkeypatch: pytest.MonkeyPatch
) -> None:
    marks = ("CanIncludeInClipboardHistory", "CanUploadToCloudClipboard")
    values = {len(mark): ctypes.c_uint32(value) for mark, value in zip(marks, (1, 0), strict=True)}
    memory = SimpleNamespace(
        GlobalSize=lambda _: 4,
        GlobalLock=lambda number: ctypes.addressof(values[number]),
        GlobalUnlock=lambda _: True,
    )
    monkeypatch.setattr(win32, "kernel32", memory)
    user32.held = set(values)
    assert win32.is_clipboard_private()


def test_a_clipboard_that_cannot_be_checked_is_not_read(user32: FakeUser32) -> None:
    user32.held = {len("CanIncludeInClipboardHistory")}
    user32.succeeds = False
    with pytest.raises(OSError):
        win32.is_clipboard_private()


@pytest.mark.parametrize("works", [True, False])
def test_sleep_suspends_and_gives_the_privilege_back(
    monkeypatch: pytest.MonkeyPatch, works: bool
) -> None:
    calls: list[object] = []

    def suspend(*args: object) -> bool:
        calls.append(args)
        return works

    monkeypatch.setattr(win32, "powrprof", SimpleNamespace(SetSuspendState=suspend))
    monkeypatch.setattr(win32, "_set_shutdown_privilege", calls.append)
    if works:
        win32.sleep()
    else:
        with pytest.raises(OSError):
            win32.sleep()
    assert calls == [True, (False, False, False), False]


@pytest.mark.parametrize("works", [True, False])
@pytest.mark.parametrize(("end", "flags"), [("restart", 0x2), ("shut_down", 0x8)])
def test_restart_and_shutdown_never_force_programs_to_close(
    monkeypatch: pytest.MonkeyPatch, works: bool, end: str, flags: int
) -> None:
    calls: list[object] = []

    def exit_windows(*args: object) -> bool:
        calls.append(args)
        return works

    monkeypatch.setattr(win32, "user32", SimpleNamespace(ExitWindowsEx=exit_windows))
    monkeypatch.setattr(win32, "_set_shutdown_privilege", calls.append)
    if works:
        getattr(win32, end)()
    else:
        with pytest.raises(OSError):
            getattr(win32, end)()
    assert calls == [True, (flags, 0x80000000), False]


class Element:
    def __init__(self, kind: int, password: int = 0, **properties: Any) -> None:
        self.CurrentControlType = kind
        self.CurrentIsPassword = password
        self.CurrentClassName = properties.get("class_name")
        self.CurrentName = properties.get("name")
        self._properties = {30043: properties.get("value"), 30046: properties.get("read_only")}
        self._properties[30040] = properties.get("text")

    def GetCurrentPropertyValue(self, number: int) -> Any:  # noqa: N802
        return bool(self._properties[number])


@pytest.mark.parametrize(
    ("element", "expected"),
    [
        (Element(50004, value=True), (True, False)),
        (Element(50004, 1, value=True), (True, True)),
        (Element(50004, value=True, read_only=True), (False, False)),
        (Element(50030, text=True), (True, False)),
        (Element(50030, value=True, read_only=True, text=True), (False, False)),
        (Element(50030), (False, False)),
        (Element(50003, value=True), (True, False)),
        (Element(50000, value=True), (False, False)),
        (Element(50004, value=True, class_name="xterm-helper-textarea"), (False, False)),
        (Element(50004, value=True, name="Terminal 1, pwsh"), (False, False)),
    ],
)
def test_focused_field(
    monkeypatch: pytest.MonkeyPatch, element: Element, expected: tuple[bool, bool]
) -> None:
    client = SimpleNamespace(GetFocusedElement=lambda: element)
    monkeypatch.setattr(uia, "_automation", lambda: client)
    assert uia.focused_field() == FocusedField(editable=expected[0], password=expected[1])


@pytest.mark.parametrize("error", [COMError(-1, "x", (None,) * 5), OSError(), ValueError()])
def test_an_unreadable_field_is_unknown(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def fail(*_: object) -> None:
        raise error

    client = SimpleNamespace(
        GetFocusedElement=fail, ElementFromHandle=fail, CreatePropertyCondition=fail
    )
    monkeypatch.setattr(uia, "_automation", lambda: client)
    assert uia.focused_field() is None and uia.chromium_name(1) is None


@pytest.mark.parametrize("root_view", [SimpleNamespace(CurrentName="Page (Private)"), None])
def test_chromium_name_comes_from_the_root_view(
    monkeypatch: pytest.MonkeyPatch, root_view: SimpleNamespace | None
) -> None:
    window = SimpleNamespace(FindFirst=lambda scope, condition: root_view, CurrentName="Page")
    client = SimpleNamespace(
        ElementFromHandle=lambda _: window, CreatePropertyCondition=lambda *_: None
    )
    monkeypatch.setattr(uia, "_automation", lambda: client)
    assert uia.chromium_name(1) == ("Page (Private)" if root_view else None)


def test_only_chromium_windows_are_asked_for_a_longer_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    classes = {1: "Chrome_WidgetWin_1", 2: "Notepad"}
    monkeypatch.setattr(win32, "list_windows", lambda: [1, 2])
    monkeypatch.setattr(win32, "window_class", classes.__getitem__)
    monkeypatch.setattr(win32, "window_app", lambda _: "a.exe")
    monkeypatch.setattr(win32, "window_title", lambda _: "Page")
    monkeypatch.setattr(win32, "is_minimized", lambda _: False)
    monkeypatch.setattr(windows, "chromium_name", lambda _: "Page (Incognito)")
    first, second = WindowsBackend().windows()
    assert first == WindowInfo(
        id=1,
        app="a.exe",
        title="Page",
        window_class="Chrome_WidgetWin_1",
        accessible_name="Page (Incognito)",
    )
    assert second.accessible_name == ""


def test_volume(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, ...]] = []
    speakers = SimpleNamespace(
        GetMasterVolumeLevelScalar=lambda: 0.2999,
        GetMute=lambda: 1,
        SetMasterVolumeLevelScalar=lambda *args: calls.append(args),
        SetMute=lambda *args: calls.append(args),
    )
    monkeypatch.setattr(WindowsBackend, "_speakers", lambda _: speakers)
    backend = WindowsBackend()
    assert backend.volume() == Volume(percent=30, muted=True)
    backend.set_volume(50)
    backend.set_muted(False)
    assert calls == [(0.5, None), (False, None)]


class FakeScreen:
    monitors = ("all", "first")

    def __enter__(self) -> "FakeScreen":
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def grab(self, monitor: str) -> SimpleNamespace:
        assert monitor == "all"
        return SimpleNamespace(rgb=b"\xff\0\0", size=(1, 1))


def test_screenshot_is_a_new_png(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(mss, "MSS", FakeScreen)
    path = tmp_path / "shots" / "a.png"
    WindowsBackend().screenshot(path)
    assert path.read_bytes().startswith(b"\x89PNG")
    with pytest.raises(FileExistsError):
        WindowsBackend().screenshot(path)


def test_a_title_cut_inside_an_emoji_stays_readable(
    user32: FakeUser32, monkeypatch: pytest.MonkeyPatch
) -> None:
    def write(window: int, buffer: Any, size: int) -> None:
        buffer.value = (
            ("a" * 199 + "\U0001f600")
            .encode("utf-16-le")[:400]
            .decode("utf-16-le", "surrogatepass")
        )

    monkeypatch.setattr(user32, "GetWindowTextW", write, raising=False)
    assert win32.window_title(1) == "a" * 199 + "\ufffd"


@pytest.mark.parametrize(
    ("module", "function", "method", "answer"),
    [
        (win32, "is_clipboard_private", lambda b: b.is_clipboard_private(), True),
        (win32, "is_input_active", lambda b: b.is_input_active(), True),
        (win32, "is_pointer_in_corner", lambda b: b.is_pointer_in_corner(), True),
        (win32, "foreground_window", lambda b: b.foreground_window(), 7),
        (win32, "focus_window", lambda b: b.focus_window(1), False),
        (windows, "focused_field", lambda b: b.focused_field(), None),
    ],
)
def test_safety_answers_reach_the_tools(
    monkeypatch: pytest.MonkeyPatch, module: Any, function: str, method: Any, answer: object
) -> None:
    monkeypatch.setattr(module, function, lambda *_: answer)
    assert method(WindowsBackend()) is answer


def test_program_names_are_lower_case(monkeypatch: pytest.MonkeyPatch) -> None:
    def name(_: int, __: int, buffer: Any, ___: Any) -> bool:
        buffer.value = r"C:\x\KeePassXC.exe"
        return True

    monkeypatch.setattr(win32, "user32", SimpleNamespace(GetWindowThreadProcessId=lambda *_: 1))
    process = SimpleNamespace(
        OpenProcess=lambda *_: 1, QueryFullProcessImageNameW=name, CloseHandle=lambda _: True
    )
    monkeypatch.setattr(win32, "kernel32", process)
    assert win32.window_app(1) == "keepassxc.exe"


def test_every_visible_window_but_jarvis_own_is_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    def text(_: int, buffer: Any, __: int) -> int:
        buffer.value = "x"
        return 1

    def visit_all(visit: Callable[[int, int], bool], _: int) -> bool:
        return all(visit(window, 0) for window in (1, 2, 3, 4, 5))

    marks: set[tuple[int, str]] = set()
    desktop = SimpleNamespace(
        EnumWindows=visit_all,
        IsWindowVisible=lambda window: window != 2,
        GetWindowTextW=text,
        GetClassNameW=text,
        GetForegroundWindow=lambda: 1,
        SetPropW=lambda window, name, value: marks.add((window, name)),
        GetPropW=lambda window, name: (window, name) in marks,
    )
    monkeypatch.setattr(win32, "user32", desktop)
    monkeypatch.setattr(win32, "dwmapi", SimpleNamespace(DwmGetWindowAttribute=lambda *_: 0))
    owners = {1: 1, 3: 1, 4: os.getpid(), 5: 9}
    monkeypatch.setattr(win32, "_process_id", owners.__getitem__)
    mark_as_jarvis(5)  # As another Jarvis process would.
    assert win32.list_windows() == [1, 3]
