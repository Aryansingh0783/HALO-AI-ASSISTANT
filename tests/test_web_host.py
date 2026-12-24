"""The windows of the interface, their pages, the channel and the global shortcut."""

import ctypes
import json
import os
from collections.abc import Callable, Iterator
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest
from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, QRect, Qt, QTimer, QUrl
from PySide6.QtGui import QCursor, QInputMethodEvent, QKeyEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWebEngineCore import QWebEnginePage
from PySide6.QtWidgets import QApplication, QWidget

from jarvis.actions import win32
from jarvis.ui.web import host as host_module
from jarvis.ui.web import shortcut as shortcut_module
from jarvis.ui.web.host import ARM_MS, SURFACES, CardGuard, WebHost
from jarvis.ui.web.placement import Box
from jarvis.ui.web.scheme import (
    CHANNEL_SCRIPT,
    is_allowed,
    read_page,
    register_scheme,
)
from jarvis.ui.web.shortcut import GlobalShortcut

# Qt accepts a new scheme only before the first application. Tests run after every file is imported.
register_scheme()

_HTML = """<!doctype html><meta charset="utf-8"><script src="./qwebchannel.js"></script>
<script type="module" src="./app.js"></script><body style="margin:0">
<button style="width:100vw;height:100vh">Approve</button>"""

# It tries what a page must not be able to do, and reports how that went.
_SCRIPT = """
new QWebChannel(qt.webChannelTransport, async (channel) => {
  const host = channel.objects.host
  const say = (id, op, data) => host.control(id, op, JSON.stringify(data))
  host.deleteLater()
  host.surface = host._surface = 'confirm'
  host.replied.connect((id, ok, body) => say(90, 'answer', [id, ok, JSON.parse(body)]))
  host.desk.connect((body) => say(91, 'event', JSON.parse(body)))
  document.addEventListener('click', (e) => say(92, 'click', e.isTrusted))
  document.addEventListener('keydown', (e) => say(93, 'key', e.key))
  const found = {}
  const attempt = async (name, work) => {
    try { found[name] = await work() } catch (error) { found[name] = 'refused' }
  }
  await attempt('own', async () => {
    const reply = await fetch('./app.js')
    return [reply.status, reply.headers.get('content-security-policy'),
            reply.headers.get('cache-control'), reply.headers.get('content-type')]
  })
  await attempt('unlisted', async () => (await fetch('./secret.txt')).status)
  await attempt('late', async () => (await fetch('./late.js')).status)
  await attempt('escape', async () => (await fetch('./%2e%2e/outside.js')).status)
  await attempt('post', async () => (await fetch('./app.js', { method: 'POST' })).ok)
  await attempt('network', async () => (await fetch('http://127.0.0.1:9/')).ok)
  await attempt('disk', async () => (await fetch('file:///C:/Windows/win.ini')).ok)
  await attempt('eval', () => eval('1'))
  await attempt('window', () => String(window.open('./index.html')))
  const media = navigator.mediaDevices
  await attempt('microphone', async () => !!(await media.getUserMedia({ audio: true })))
  say(7, 'boot', found)
})
"""


def _until(done: Callable[[], bool], seconds: float = 15) -> None:
    """Run Qt until something happened. QTest.qWait blocks as long as a web page is open."""
    loop = QEventLoop()
    check = QTimer()
    check.timeout.connect(lambda: loop.quit() if done() else None)
    check.start(5)
    limit = QTimer()
    limit.setSingleShot(True)
    limit.timeout.connect(loop.quit)
    limit.start(round(seconds * 1000))
    loop.exec()
    assert done(), "it did not happen in time"


def _pause(milliseconds: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


class Desk:
    """Records the calls of the pages."""

    def __init__(self, host: WebHost) -> None:
        self.calls: list[tuple[str, int, str, Any]] = []
        host.called.connect(self._add)

    def _add(self, surface: str, call: int, op: str, body: str) -> None:
        self.calls.append((surface, call, op, json.loads(body)))

    def of(self, op: str, surface: str = "") -> list[tuple[str, int, str, Any]]:
        return [c for c in self.calls if c[2] == op and surface in {"", c[0]}]


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    folder = tmp_path / "page"
    folder.mkdir()
    (folder / "index.html").write_text(_HTML, "utf-8")
    (folder / "app.js").write_text(_SCRIPT, "utf-8")
    (folder / "secret.txt").write_text("not part of the page", "utf-8")
    (tmp_path / "outside.js").write_text("1", "utf-8")
    return folder


@pytest.fixture
def host(qt: QApplication, folder: Path) -> Iterator[WebHost]:
    host = WebHost(folder, protect=False)
    yield host
    host.close()


class FakeUser32:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []
        self.protects = 1
        self.foreground: int | None = 4242
        self.free = {0x4003, 0x4005}

    def SetWindowDisplayAffinity(self, window: int, mode: int) -> int:  # noqa: N802
        self.calls.append(("affinity", window, mode))
        return self.protects

    def GetForegroundWindow(self) -> int | None:  # noqa: N802
        return self.foreground

    def SetForegroundWindow(self, window: int) -> int:  # noqa: N802
        self.calls.append(("front", window))
        return 1

    def RegisterHotKey(self, window: None, key_id: int, modifiers: int, key: int) -> bool:  # noqa: N802
        self.calls.append(("register", modifiers, key))
        return modifiers in self.free

    def UnregisterHotKey(self, window: None, key_id: int) -> int:  # noqa: N802
        self.calls.append(("unregister", key_id))
        return 1


@pytest.fixture
def user32(monkeypatch: pytest.MonkeyPatch) -> FakeUser32:
    """Let the host believe that it is on a real desktop, without one."""
    fake = FakeUser32()
    monkeypatch.setattr(host_module, "_user32", fake)
    monkeypatch.setattr(shortcut_module, "_user32", fake)
    monkeypatch.setattr(host_module, "_has_real_windows", lambda: True)
    return fake


def _key(kind: QEvent.Type, *, held: bool = False, key: Qt.Key = Qt.Key.Key_Return) -> QKeyEvent:
    return QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier, "\r", held)


# The page files


def test_only_files_of_the_page_are_listed(folder: Path) -> None:
    (folder / "sub").mkdir()
    (folder / "sub" / "deep.js").write_text("1", "utf-8")
    files = read_page(folder)
    assert set(files) == {"/index.html", "/app.js", f"/{CHANNEL_SCRIPT}"}
    assert b"QWebChannel" in files[f"/{CHANNEL_SCRIPT}"][1]
    assert files["/app.js"][0].startswith(b"text/javascript")


def test_a_page_that_was_not_built_is_reported(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="not built"):
        read_page(tmp_path)


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("jarvis://app/app.js", True),
        ("data:image/png;base64,AA", True),
        ("blob:jarvis://app/1", True),
        ("jarvis://other/app.js", False),
        ("jarvis://app.example/app.js", False),
        ("http://127.0.0.1:11434/", False),
        ("https://example.com/", False),
        ("ws://127.0.0.1/", False),
        ("file:///C:/Windows/win.ini", False),
        ("chrome://gpu/", False),
        ("devtools://devtools/", False),
    ],
)
def test_the_gate_lets_only_the_page_itself_through(url: str, allowed: bool) -> None:
    assert is_allowed(QUrl(url)) is allowed


def test_chromium_flags_are_added_and_remote_control_is_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QTWEBENGINE_REMOTE_DEBUGGING", "9222")
    monkeypatch.setenv(
        "QTWEBENGINE_CHROMIUM_FLAGS", "--mine --remote-debugging-port=9222 --disable-pinch"
    )
    register_scheme()
    flags = os.environ["QTWEBENGINE_CHROMIUM_FLAGS"].split()
    assert "QTWEBENGINE_REMOTE_DEBUGGING" not in os.environ
    assert flags[0] == "--mine" and flags.count("--disable-pinch") == 1
    assert "--disable-background-timer-throttling" in flags
    assert not any("remote-debugging" in flag for flag in flags)


# Real pages


def test_pages_talk_to_python_and_reach_nothing_else(host: WebHost, folder: Path) -> None:
    (folder / "late.js").write_text("1", "utf-8")
    desk = Desk(host)
    host.load()
    _until(lambda: len(desk.of("boot")) == len(SURFACES))
    # Every page claimed to be "confirm".
    assert {call[0] for call in desk.of("boot")} == set(SURFACES)
    assert len({call[1] for call in desk.of("boot")}) == len(SURFACES)
    for _, _, _, found in desk.of("boot"):
        status, policy, caching, kind = found.pop("own")
        assert (status, caching) == (200, "no-store") and kind.startswith("text/javascript")
        rules = policy.split("; ")
        assert {"default-src 'none'", "script-src 'self'", "connect-src 'self'"} <= set(rules)
        assert "http" not in policy and "unsafe-eval" not in policy
        assert found.pop("window") == "null"
        for name in ("unlisted", "late", "escape"):
            assert found.pop(name) in {404, "refused"}
        assert found.pop("post") in {False, "refused"}
        assert found and set(found.values()) == {"refused"}

    call = desk.of("boot", "widget")[0][1]
    host.reply("console", call, True, "from the wrong window")
    host.reply("widget", call, False, "No.\u2028\ud800</script>")
    host.reply("widget", call, True, "a second answer")
    host.emit("widget", "status", {"text": "é\u2029", "n": 1})
    _until(lambda: bool(desk.of("event")))
    assert [c[3] for c in desk.of("answer")] == [[7, False, "No.\u2028\ud800</script>"]]
    assert [(c[0], c[3]) for c in desk.of("event")] == [
        ("widget", {"kind": "status", "payload": {"text": "é\u2029", "n": 1}})
    ]


def test_an_early_click_never_reaches_the_card_even_after_a_crash(host: WebHost) -> None:
    desk = Desk(host)
    died: list[str] = []
    host.died.connect(died.append)
    host.load()
    _until(lambda: bool(desk.of("boot", "confirm")))
    old_call = desk.of("boot", "confirm")[0][1]
    host.show_card()
    psutil.Process(host._pages["confirm"].renderProcessPid()).kill()
    _until(lambda: died == ["confirm"])
    assert not host.is_visible("confirm") and not host.card_is_armed()
    _until(lambda: len(desk.of("boot", "confirm")) == 2)
    host.reply("confirm", old_call, True, "for the page that is gone")

    host.show_card()
    # The widget that gets the input belongs to the new process.
    inner = host._views["confirm"].focusProxy()
    assert isinstance(inner, QWidget)
    QTest.mouseClick(inner, Qt.MouseButton.LeftButton, pos=QPoint(50, 50))
    QTest.keyClick(inner, Qt.Key.Key_Return)
    _pause(100)
    assert not desk.of("click") and not desk.of("key") and not desk.of("answer")
    host._guard._arm()
    assert host.card_is_armed()
    QTest.mouseClick(inner, Qt.MouseButton.LeftButton, pos=QPoint(50, 50))
    _until(lambda: bool(desk.of("click", "confirm")))
    assert desk.of("click")[0][3] is True


# What a page may open


def test_a_page_cannot_leave_its_own_address(host: WebHost) -> None:
    typed = QWebEnginePage.NavigationType.NavigationTypeTyped
    page = host._pages["widget"]
    own = "jarvis://app/index.html?surface=widget"
    assert page.acceptNavigationRequest(QUrl(own), typed, True)
    assert page.acceptNavigationRequest(QUrl(own + "#top"), typed, True)
    for url in (
        "jarvis://app/index.html?surface=confirm",
        "jarvis://app/index.html",
        "https://example.com/",
        "file:///C:/Windows/win.ini",
        "data:text/html,x",
    ):
        assert not page.acceptNavigationRequest(QUrl(url), typed, True)
    assert not page.acceptNavigationRequest(QUrl(own), typed, False)


def test_only_the_console_opens_a_file_picker(
    host: WebHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(QWebEnginePage, "chooseFiles", lambda *_: ["C:/a.png"])
    one = QWebEnginePage.FileSelectionMode.FileSelectOpen
    assert host._pages["console"].chooseFiles(one, [], []) == ["C:/a.png"]
    for surface in ("widget", "overlay", "confirm"):
        assert host._pages[surface].chooseFiles(one, [], []) == []


def test_what_cannot_be_sent_is_an_error(host: WebHost) -> None:
    with pytest.raises(ValueError):
        host.emit("widget", "level", float("nan"))
    with pytest.raises(TypeError):
        host.emit("widget", "thing", object())
    with pytest.raises(ValueError, match="Unknown window"):
        host.emit("phone", "thing", 1)


# The windows


def test_window_flags(host: WebHost) -> None:
    window, attribute = Qt.WindowType, Qt.WidgetAttribute
    for surface in ("widget", "overlay", "confirm"):
        view = host._views[surface]
        for flag in (window.FramelessWindowHint, window.WindowStaysOnTopHint, window.Tool):
            assert view.windowFlags() & flag == flag
        assert view.testAttribute(attribute.WA_TranslucentBackground)
        assert host._pages[surface].backgroundColor().alpha() == 0
    overlay = host._views["overlay"].windowFlags()
    assert overlay & window.WindowDoesNotAcceptFocus and overlay & window.WindowTransparentForInput
    assert not host._views["confirm"].windowFlags() & window.WindowTransparentForInput
    assert not host._views["console"].windowFlags() & window.FramelessWindowHint


def test_show_hide_and_close(host: WebHost) -> None:
    asked: list[str] = []
    host.close_requested.connect(asked.append)
    assert not any(host.is_visible(surface) for surface in SURFACES)
    host.show_widget()
    host.show_console(focus=False)
    host._views["widget"].close()
    host._views["console"].close()
    assert asked == ["widget", "console"]
    assert host.is_visible("widget") and host.is_visible("console")
    host.minimize_console()
    assert not host.is_visible("console")
    host.show_console()
    assert host.is_visible("console")
    host.hide("widget")
    host.hide("console")
    assert not host.is_visible("widget") and not host.is_visible("console")


def test_the_widget_reports_its_focus(host: WebHost) -> None:
    changes: list[bool] = []
    host.focus_changed.connect(changes.append)
    host.show_widget(focus=True)
    _until(host.widget_has_focus)
    host.show_console(focus=True)
    _until(lambda: not host.widget_has_focus())
    assert changes == [True, False]


@pytest.mark.parametrize("size", [(1920, 1040), (1366, 728), (800, 560)])
def test_the_console_opens_inside_the_screen(
    host: WebHost, monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    area = QRect(100, 50, *size)
    screen = SimpleNamespace(availableGeometry=lambda: area)
    monkeypatch.setattr(host, "_screen_of_cursor", lambda: screen)
    host._place_console()
    console = host._views["console"]
    assert area.contains(console.geometry())
    assert console.width() == min(1220, size[0] - 16)
    assert console.minimumWidth() <= 940 and console.minimumHeight() <= 660
    assert abs(console.geometry().center().x() - area.center().x()) <= 1


def test_the_widget_grows_around_its_middle_or_its_pin(host: WebHost) -> None:
    def resize(view: str, **changes: Any) -> Box:
        given: dict[str, Any] = {
            "bar": 424,
            "width": None,
            "height": None,
            "pin": None,
            "anchor": False,
        }
        host.resize_widget(view, **(given | changes))
        return host.widget_box()

    area = QApplication.primaryScreen().availableGeometry()
    first = host.widget_box()
    assert first[2:] == (424, 52) and first.y == area.y() + 5
    small = resize("pebble")
    assert small[1:] == (first.y, 44, 44)
    assert abs(small.x + 22 - (first.x + 212)) <= 1
    pin = (300.0, 200.0)
    assert resize("rest", pin=pin) == Box(173, 200, 254, 42)
    # A running task shrinks in place, wherever the pin is.
    resize("compose", anchor=True)
    assert resize("compact", pin=pin).y == area.y() + 5
    assert resize("compact", pin=pin, anchor=True).y == 200
    # A pin on a screen that was unplugged does not count.
    assert resize("compose", pin=(99999.0, 9.0), anchor=True).y == area.y() + 5
    assert resize("compose", width=330)[2] == 424
    assert resize("compose", width=500, height=90)[2:] == (500, 90)
    with pytest.raises(ValueError, match="size"):
        resize("huge")


def test_dragging_follows_the_cursor_and_stays_on_the_screen(
    host: WebHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    cursor = QPoint(300, 300)
    monkeypatch.setattr(QCursor, "pos", lambda: cursor)
    assert host.move_widget(20, 10) == (280 + 212, 290)
    assert host.widget_box() == Box(280, 290, 424, 52)
    cursor = QPoint(1, 1)
    assert host.move_widget(20, 10) == (212, 0)
    for point in ((-1, 0), (0, 601), (801, 0), (float("nan"), 0)):
        with pytest.raises(ValueError):
            host.move_widget(*point)


def test_the_widget_moves_off_a_target(host: WebHost) -> None:
    area = QApplication.primaryScreen().availableGeometry()
    host.show_widget()
    before = host.widget_box()
    host.show_target(Box(before.x, before.y + 200, 50, 20), 5)
    assert host.widget_box() == before
    host.show_target(Box(before.x + 5, before.y + 5, 50, 20), 5)
    moved = host.widget_box()
    assert moved.x == before.x and moved.y == area.y() + area.height() - 52 - 12
    host.show_target(Box(moved.x, moved.y, 50, 20), 5)
    assert host.widget_box().y == area.y() + 12


def test_a_newer_overlay_cancels_the_end_of_the_older(host: WebHost) -> None:
    host.show_target(Box(100, 100, 200, 60), 0.05)
    assert host._views["overlay"].geometry().getRect() == (87, 87, 226, 86)
    host.show_label(0.3)
    assert host._views["overlay"].size().toTuple() == (380, 74)
    _pause(120)
    assert host.is_visible("overlay")
    _until(lambda: not host.is_visible("overlay"), 2)


def test_themes(host: WebHost) -> None:
    try:
        assert host.set_theme("dark") is True
        assert host._pages["console"].backgroundColor().name() == "#0e1113"
        assert host.set_theme("light") is False
        assert host._pages["console"].backgroundColor().name() == "#ffffff"
        with pytest.raises(ValueError, match="theme"):
            host.set_theme("pink")
    finally:
        host.set_theme("system")


def test_every_window_is_marked_and_protected(
    qt: QApplication, folder: Path, user32: FakeUser32, monkeypatch: pytest.MonkeyPatch
) -> None:
    marked: list[int] = []
    monkeypatch.setattr(win32, "mark_as_jarvis", marked.append)
    host = WebHost(folder)
    host.show_console(focus=False)
    host.show_widget()
    host.show_label()
    host.show_card()
    handles = {int(view.winId()) for view in host._views.values()}
    assert len(handles) == 4 and set(marked) == handles
    assert {c[1:] for c in user32.calls if c[0] == "affinity"} == {(h, 0x11) for h in handles}
    assert host.is_protected()
    user32.protects = 0
    host.hide("widget")
    host.show_widget()
    assert not host.is_protected()
    host.close()


def test_closing_twice_and_late_calls_do_no_harm(host: WebHost) -> None:
    host.close()
    host.close()
    host.emit("widget", "late", {})
    host.reply("widget", 1, True, None)


# The approval card


@pytest.fixture
def guard(host: WebHost) -> CardGuard:
    host.show_card()
    return host._guard


def test_nothing_counts_before_the_delay(host: WebHost, guard: CardGuard) -> None:
    kinds = QEvent.Type
    assert ARM_MS >= 1000 and guard._timer.interval() == ARM_MS
    assert guard._timer.timerType() is Qt.TimerType.PreciseTimer
    assert host.is_visible("confirm") and not host.card_is_armed()
    for kind in (kinds.KeyPress, kinds.KeyRelease, kinds.ShortcutOverride):
        assert guard.refuses(_key(kind))
    guard._arm()
    assert host.card_is_armed()
    assert not guard.refuses(_key(kinds.ShortcutOverride))
    assert not guard.refuses(_key(kinds.KeyPress))
    assert not guard.refuses(_key(kinds.KeyRelease))


def test_an_early_press_restarts_the_delay(host: WebHost, guard: CardGuard) -> None:
    _pause(60)
    before = guard._timer.remainingTime()
    QTest.mouseClick(host._views["confirm"], Qt.MouseButton.LeftButton)
    assert guard._timer.remainingTime() > before
    _pause(60)
    before = guard._timer.remainingTime()
    QTest.keyPress(host._views["confirm"], Qt.Key.Key_Space)
    assert guard._timer.remainingTime() > before


def test_a_release_without_its_own_press_is_dropped(guard: CardGuard) -> None:
    kinds = QEvent.Type
    guard.refuses(_key(kinds.KeyPress))
    guard._arm()
    assert guard.refuses(_key(kinds.KeyRelease))
    assert guard._refuses_button(("mouse", 1), is_press=False)
    assert not guard._refuses_button(("mouse", 1), is_press=True)
    assert guard._refuses_button(("mouse", 2), is_press=False)
    assert not guard._refuses_button(("mouse", 1), is_press=False)


def test_a_held_key_never_counts(guard: CardGuard) -> None:
    guard._arm()
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.ShortcutOverride):
        assert guard.refuses(_key(kind, held=True))


def test_other_ways_of_input_are_refused(guard: CardGuard) -> None:
    guard._arm()
    assert guard.refuses(QInputMethodEvent())
    wheel = QWheelEvent(
        QPointF(5, 5),
        QPointF(5, 5),
        QPoint(),
        QPoint(0, 120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.ControlModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    assert guard.refuses(wheel)


def test_a_hang_does_not_count_as_time_to_read(
    guard: CardGuard, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(guard, "_clock", SimpleNamespace(elapsed=lambda: 1900, start=lambda: None))
    guard._arm()
    assert not guard.armed and guard._timer.isActive()


def test_the_next_card_and_a_hidden_card_are_not_armed(host: WebHost, guard: CardGuard) -> None:
    guard._arm()
    host.show_card()
    assert not host.card_is_armed()
    guard._arm()
    host.hide("confirm")
    assert not host.card_is_armed() and not guard._timer.isActive()


def test_the_card_arms_by_itself(host: WebHost, guard: CardGuard) -> None:
    _until(host.card_is_armed, 3)


def test_closing_the_card_asks_the_desk(host: WebHost, guard: CardGuard) -> None:
    asked: list[str] = []
    host.close_requested.connect(asked.append)
    host._views["confirm"].close()
    assert asked == ["confirm"]


def test_the_card_opens_beside_the_widget(host: WebHost) -> None:
    host.show_widget()
    host.show_card()
    card = host._views["confirm"].geometry()
    assert card.size().toTuple() == (424, 226)
    assert not card.intersects(host._views["widget"].geometry())


def test_the_card_leaves_the_focus_to_other_programs(
    host: WebHost, user32: FakeUser32, monkeypatch: pytest.MonkeyPatch
) -> None:
    card = host._views["confirm"]
    monkeypatch.setattr(QApplication, "activeWindow", lambda: None)
    host.show_card()
    assert card.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    host.hide("confirm")
    assert ("front", 4242) not in user32.calls

    monkeypatch.setattr(QApplication, "activeWindow", lambda: card)
    host.show_card()
    _until(card.isActiveWindow)
    # A second card must not take the first for the window to go back to.
    user32.foreground = int(card.winId())
    host.show_card()
    host.hide("confirm")
    assert [c for c in user32.calls if c[0] == "front"] == [("front", 4242)]


# The shortcut


def _press(shortcut: GlobalShortcut, message: int, key_id: int) -> object:
    received = wintypes.MSG(message=message, wParam=key_id)
    return shortcut._messages.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(received))


def test_the_first_free_shortcut_wins(qt: QApplication, user32: FakeUser32) -> None:
    shortcut = GlobalShortcut()
    assert shortcut.register() == shortcut.name == "Ctrl+Alt+Space"
    assert shortcut.register() == "Ctrl+Alt+Space"
    assert user32.calls == [("register", 0x4003, 0x20)]
    shortcut.close()
    shortcut.close()
    assert shortcut.name == "" and len(user32.calls) == 2

    user32.free = {0x4005}
    assert shortcut.register() == "Alt+Shift+Space"
    shortcut.close()
    user32.free = set()
    assert shortcut.register() == ""


def test_only_its_own_message_is_a_press(qt: QApplication, user32: FakeUser32) -> None:
    shortcut = GlobalShortcut()
    pressed: list[bool] = []
    shortcut.pressed.connect(lambda: pressed.append(True))
    shortcut.register()
    assert _press(shortcut, 0x0312, shortcut_module._ID) == (True, 0)
    assert _press(shortcut, 0x0312, 1) == (False, 0)
    assert _press(shortcut, 0x0100, shortcut_module._ID) == (False, 0)
    assert pressed == [True]
    shortcut.close()
