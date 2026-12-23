"""The four windows that show the interface, and the channel between their pages and Python."""

import ctypes
import json
import time
from collections.abc import Sequence
from ctypes import wintypes
from pathlib import Path
from typing import Literal, get_args

import shiboken6
from pydantic import BaseModel
from PySide6.QtCore import (
    QChildEvent,
    QElapsedTimer,
    QEvent,
    QObject,
    QPoint,
    QRect,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QCursor,
    QGuiApplication,
    QKeyEvent,
    QMouseEvent,
    QScreen,
    QShowEvent,
    QWheelEvent,
)
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import (
    QWebEngineDownloadRequest,
    QWebEngineFileSystemAccessRequest,
    QWebEnginePage,
    QWebEnginePermission,
    QWebEngineProfile,
    QWebEngineSettings,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QWidget

from jarvis.actions import win32
from jarvis.ui.web.placement import (
    BAR_WIDTH,
    CARD,
    LABEL,
    MAX_BAR,
    MIN_BAR,
    VIEWS,
    Box,
    place_card,
    place_reticle,
    place_widget,
    widget_size,
)
from jarvis.ui.web.scheme import ORIGIN, PageFiles, RequestGate

Surface = Literal["console", "widget", "overlay", "confirm"]
SURFACES: tuple[Surface, ...] = get_args(Surface)

# A click or key press that was already on its way when the card appeared must not approve.
ARM_MS = 1000
_LATE_MS = 250
_CONSOLE = (1220, 806)
_CONSOLE_MIN = (940, 660)
# Room for the frame that Windows draws around the console.
_FRAME = (16, 40)
_CLEAR = 12
_DARK, _LIGHT = QColor(15, 22, 34), QColor(249, 251, 254)
_MAX_RELOADS, _RELOAD_WINDOW_S = 3, 60.0
_RELOAD_MS = 200
_SCHEMES = {
    "system": Qt.ColorScheme.Unknown,
    "light": Qt.ColorScheme.Light,
    "dark": Qt.ColorScheme.Dark,
}

_FLOATING = (
    Qt.WindowType.Tool
    | Qt.WindowType.FramelessWindowHint
    | Qt.WindowType.WindowStaysOnTopHint
    | Qt.WindowType.NoDropShadowWindowHint
)
_FLAGS: dict[Surface, Qt.WindowType] = {
    "console": Qt.WindowType.Window,
    "widget": _FLOATING,
    "overlay": _FLOATING
    | Qt.WindowType.WindowDoesNotAcceptFocus
    | Qt.WindowType.WindowTransparentForInput,
    "confirm": _FLOATING,
}
_TITLES: dict[Surface, str] = {
    "console": "Jarvis",
    "widget": "Jarvis widget",
    "overlay": "Jarvis overlay",
    "confirm": "Jarvis confirm",
}

_Type = QEvent.Type
_PRESSES = {_Type.MouseButtonPress, _Type.MouseButtonDblClick}
_KEYS = {_Type.KeyPress, _Type.KeyRelease, _Type.ShortcutOverride}
_DROPS = {_Type.DragEnter, _Type.DragMove, _Type.DragLeave, _Type.Drop}
# Ways of input that the card does without. A click by touch still arrives as a mouse click.
_NEVER_ON_CARD = {
    _Type.TouchBegin,
    _Type.TouchUpdate,
    _Type.TouchEnd,
    _Type.TouchCancel,
    _Type.TabletPress,
    _Type.TabletMove,
    _Type.TabletRelease,
    _Type.InputMethod,
    _Type.NativeGesture,
}

# A private instance, so these signatures cannot clash with those of other libraries.
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_EXCLUDE_FROM_CAPTURE = 0x11


def _has_real_windows() -> bool:
    """Whether Qt draws on the real desktop, which it does not in a test."""
    return QGuiApplication.platformName() == "windows"


def _plain(value: object) -> object:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    raise TypeError(f"{type(value).__name__} cannot be sent to a page")


def _to_json(value: object) -> str:
    # ASCII only, so no character can end a line or be half of a pair. NaN is not JSON.
    return json.dumps(value, allow_nan=False, default=_plain)


def _box(rect: QRect) -> Box:
    return Box(rect.x(), rect.y(), rect.width(), rect.height())


def _screen_at(x: float, y: float) -> QScreen | None:
    return QGuiApplication.screenAt(QPoint(round(x), round(y)))


def scale_down(
    x: float, y: float, width: float, height: float, screens: Sequence[tuple[Box, float]]
) -> Box:
    """Convert physical pixels, given each screen in logical pixels with its scale.

    Qt keeps the physical position of a screen's corner and scales only what lies inside it.
    """
    middle_x, middle_y = x + width / 2, y + height / 2

    def distance(screen: tuple[Box, float]) -> float:
        area, scale = screen
        right, bottom = area.x + area.width * scale, area.y + area.height * scale
        return max(area.x - middle_x, middle_x - right, 0) + max(
            area.y - middle_y, middle_y - bottom, 0
        )

    area, scale = min(screens, key=distance)
    return Box(
        round(area.x + (x - area.x) / scale),
        round(area.y + (y - area.y) / scale),
        round(width / scale),
        round(height / scale),
    )


def to_logical(x: float, y: float, width: float, height: float) -> Box:
    """Convert a rectangle from Windows, such as a control's, to Qt's logical pixels."""
    screens = [
        (_box(screen.geometry()), screen.devicePixelRatio()) for screen in QGuiApplication.screens()
    ]
    return scale_down(x, y, width, height, screens)


class _Channel(QObject):
    """What a page can reach. It knows its own surface, so a page cannot claim another."""

    replied = Signal(int, bool, str)
    desk = Signal(str)

    def __init__(self, host: "WebHost", surface: Surface, parent: QObject) -> None:
        super().__init__(parent)
        self._host = host
        self._surface = surface

    @Slot(int, str, str)
    def control(self, call: int, op: str, body: str) -> None:
        self._host._receive(self._surface, call, op, body)

    def event(self, event: QEvent) -> bool:
        # Qt also lets the page call deleteLater, which would cut it off without a word.
        return event.type() == _Type.DeferredDelete or super().event(event)


class _Page(QWebEnginePage):
    """Stays on its own address and is given nothing that the interface does not use."""

    def __init__(self, profile: QWebEngineProfile, surface: Surface, parent: QObject) -> None:
        super().__init__(profile, parent)
        self._surface = surface
        query = "" if surface == "console" else f"?surface={surface}"
        self.home = QUrl(f"{ORIGIN}index.html{query}")
        settings, option = self.settings(), QWebEngineSettings.WebAttribute
        for unused in (
            option.LocalContentCanAccessFileUrls,
            option.LocalContentCanAccessRemoteUrls,
            option.JavascriptCanOpenWindows,
            option.JavascriptCanPaste,
            option.PluginsEnabled,
            option.PdfViewerEnabled,
            option.FullScreenSupportEnabled,
            option.ScreenCaptureEnabled,
        ):
            settings.setAttribute(unused, False)
        # For the console's Copy buttons.
        settings.setAttribute(option.JavascriptCanAccessClipboard, surface == "console")
        self.permissionRequested.connect(self._refuse_permission)
        self.fileSystemAccessRequested.connect(self._refuse_file_access)

    @Slot(QWebEnginePermission)
    def _refuse_permission(self, permission: QWebEnginePermission) -> None:
        permission.deny()

    @Slot(QWebEngineFileSystemAccessRequest)
    def _refuse_file_access(self, request: QWebEngineFileSystemAccessRequest) -> None:
        request.reject()

    def acceptNavigationRequest(  # noqa: N802
        self, url: QUrl | str, kind: QWebEnginePage.NavigationType, is_main_frame: bool
    ) -> bool:
        address = QUrl(url).toString().partition("#")[0]
        return is_main_frame and address == self.home.toString()

    def chooseFiles(  # noqa: N802
        self,
        mode: QWebEnginePage.FileSelectionMode,
        old_files: Sequence[str],
        mime_types: Sequence[str],
    ) -> list[str]:
        if self._surface != "console":
            return []
        return super().chooseFiles(mode, old_files, mime_types)


class _Guard(QObject):
    """Filters the input of a view before its page sees it."""

    def __init__(self, view: QWebEngineView) -> None:
        super().__init__(view)
        self._view = view
        self.watch()

    def watch(self) -> None:
        for widget in (self._view, self._view.focusProxy(), *self._view.findChildren(QWidget)):
            if widget is not None:
                # Installing it again only moves it to the front.
                widget.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == _Type.ChildAdded and isinstance(event, QChildEvent):
            # The widget that receives the input appears when the page loads, and again if its
            # process is replaced.
            if event.child().isWidgetType():
                event.child().installEventFilter(self)
            return False
        if self.refuses(event):
            event.accept()
            return True
        if event.type() in _DROPS:
            event.ignore()
            return True
        return False

    def refuses(self, event: QEvent) -> bool:
        # Ctrl and the wheel would zoom the page inside its fixed window.
        return isinstance(event, QWheelEvent) and bool(
            event.modifiers() & Qt.KeyboardModifier.ControlModifier
        )


class CardGuard(_Guard):
    """Lets a press through only if the card has been on the screen long enough to be read."""

    def __init__(self, view: QWebEngineView) -> None:
        self._down: set[tuple[str, int]] = set()
        self._armed = False
        super().__init__(view)
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        # A coarse timer may fire 5 percent early.
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(ARM_MS)
        self._timer.timeout.connect(self._arm)

    @property
    def armed(self) -> bool:
        return self._armed

    def start(self) -> None:
        self.watch()
        self._armed = False
        self._down.clear()
        self._restart()

    def stop(self) -> None:
        self._armed = False
        self._down.clear()
        self._timer.stop()

    def _restart(self) -> None:
        self._clock.start()
        self._timer.start()

    @Slot()
    def _arm(self) -> None:
        if self._clock.elapsed() > ARM_MS + _LATE_MS:
            # The program hung, so clicks made while the card was not drawn may still be queued.
            self._restart()
        else:
            self._armed = True

    def refuses(self, event: QEvent) -> bool:
        kind = event.type()
        if kind in _NEVER_ON_CARD:
            return True
        if kind in _KEYS and isinstance(event, QKeyEvent):
            if event.isAutoRepeat():
                return True
            if kind == _Type.ShortcutOverride:
                return not self._armed
            key = event.nativeScanCode() or event.key()
            return self._refuses_button(("key", key), kind == _Type.KeyPress)
        if isinstance(event, QMouseEvent):
            if kind == _Type.MouseMove:
                return not self._armed
            return self._refuses_button(("mouse", event.button().value), kind in _PRESSES)
        if kind == _Type.Wheel and not self._armed:
            return True
        return super().refuses(event)

    def _refuses_button(self, button: tuple[str, int], is_press: bool) -> bool:
        if is_press:
            if self._armed:
                self._down.add(button)
            else:
                # Someone who is still clicking has not read it yet.
                self._restart()
            return not self._armed
        # A release counts only after its own press did.
        if button not in self._down:
            return True
        self._down.remove(button)
        return False


class _View(QWebEngineView):
    close_asked = Signal()
    activation_changed = Signal()
    handle_changed = Signal()

    def __init__(self, surface: Surface) -> None:
        super().__init__()
        self.setWindowFlags(_FLAGS[surface])
        self.setWindowTitle(_TITLES[surface])
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.setAcceptDrops(False)
        if surface != "console":
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.setStyleSheet("background: transparent")
            self.setMinimumSize(1, 1)
        if surface == "overlay":
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def event(self, event: QEvent) -> bool:
        if event.type() == _Type.WinIdChange:
            # Later, because Qt sends this while it is still making or removing the window.
            QTimer.singleShot(0, self, self.handle_changed.emit)
        elif event.type() == _Type.ActivationChange:
            self.activation_changed.emit()
        return super().event(event)

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        self.handle_changed.emit()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        event.ignore()
        self.close_asked.emit()


class WebHost(QObject):
    """Owns the windows. What they mean is decided by whoever listens to `called`."""

    called = Signal(str, int, str, str)
    close_requested = Signal(str)
    focus_changed = Signal(bool)
    died = Signal(str)

    def __init__(self, page: Path, *, protect: bool = True) -> None:
        super().__init__()
        self._protect = protect
        self._unprotected: set[Surface] = set()
        self._closed = False
        self._next_call = 0
        # A page counts its calls from 1 again after a reload, so each gets a number of its own.
        self._calls: dict[int, tuple[Surface, int]] = {}
        self._deaths: dict[Surface, list[float]] = {surface: [] for surface in SURFACES}
        self._had_focus = False
        self._console_placed = False
        self._before_card = 0

        # Without a name the profile keeps nothing on the disk.
        self._profile = QWebEngineProfile()
        self._profile.setPersistentPermissionsPolicy(
            QWebEngineProfile.PersistentPermissionsPolicy.AskEveryTime
        )
        self._gate = RequestGate()
        self._profile.setUrlRequestInterceptor(self._gate)
        self._files = PageFiles(page)
        self._profile.installUrlSchemeHandler(b"jarvis", self._files)
        self._profile.downloadRequested.connect(self._refuse_download)

        self._views: dict[Surface, _View] = {}
        self._pages: dict[Surface, _Page] = {}
        self._channels: dict[Surface, _Channel] = {}
        for surface in SURFACES:
            self._open(surface)
        self._guard = CardGuard(self._views["confirm"])
        self._others = [_Guard(self._views[s]) for s in SURFACES if s != "confirm"]

        self._overlay_timer = QTimer(self)
        self._overlay_timer.setSingleShot(True)
        self._overlay_timer.timeout.connect(self._views["overlay"].hide)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._paint_console)
        self._paint_console()

        self._views["widget"].activation_changed.connect(self._check_focus)
        self._views["confirm"].resize(*CARD)
        self._views["overlay"].resize(*LABEL)
        self.resize_widget("compose", bar=BAR_WIDTH, width=None, height=None, pin=None, anchor=True)

    def _open(self, surface: Surface) -> None:
        view = _View(surface)
        page = _Page(self._profile, surface, view)
        if surface != "console":
            page.setBackgroundColor(Qt.GlobalColor.transparent)
        channel = QWebChannel(page)
        reachable = _Channel(self, surface, page)
        channel.registerObject("host", reachable)
        page.setWebChannel(channel)
        view.setPage(page)
        page.loadStarted.connect(lambda: self._forget_calls(surface))
        page.renderProcessTerminated.connect(lambda *_: self._page_died(surface))
        view.close_asked.connect(lambda: self.close_requested.emit(surface))
        view.handle_changed.connect(lambda: self._mark(surface))
        self._views[surface] = view
        self._pages[surface] = page
        self._channels[surface] = reachable

    def load(self) -> None:
        for page in self._pages.values():
            page.load(page.home)

    # The channel

    def _receive(self, surface: Surface, call: int, op: str, body: str) -> None:
        self._next_call = self._next_call % 0x7FFFFFFF + 1
        self._calls[self._next_call] = (surface, call)
        self.called.emit(surface, self._next_call, op, body)

    def _forget_calls(self, surface: Surface) -> None:
        self._calls = {n: call for n, call in self._calls.items() if call[0] != surface}

    def reply(self, surface: str, call: int, ok: bool, value: object) -> None:
        """Answer a call once. An answer to a page that was reloaded since is dropped."""
        body = _to_json(value)
        waiting = self._calls.get(call)
        if waiting is None or waiting[0] != surface:
            return
        del self._calls[call]
        self._channels[waiting[0]].replied.emit(waiting[1], ok, body)

    def emit(self, surface: str, kind: str, payload: object) -> None:  # type: ignore[override]
        body = _to_json({"kind": kind, "payload": payload})
        if not self._closed:
            self._channels[self._known(surface)].desk.emit(body)

    # Windows

    @staticmethod
    def _known(surface: str) -> Surface:
        for known in SURFACES:
            if surface == known:
                return known
        raise ValueError(f"Unknown window: {surface}")

    def _show(self, surface: Surface, focus: bool) -> None:
        view = self._views[surface]
        view.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, not focus)
        view.show()
        view.raise_()
        if focus:
            view.activateWindow()
            view.setFocus()

    def show_console(self, *, focus: bool = True) -> None:
        console = self._views["console"]
        if not self._console_placed:
            self._place_console()
        if console.isMinimized():
            # Keeps it maximised if it was.
            console.setWindowState(console.windowState() & ~Qt.WindowState.WindowMinimized)
        self._show("console", focus)

    def _place_console(self) -> None:
        self._console_placed = True
        area = _box(self._screen_of_cursor().availableGeometry())
        most = area.width - _FRAME[0], area.height - _FRAME[1]
        width, height = min(_CONSOLE[0], most[0]), min(_CONSOLE[1], most[1])
        console = self._views["console"]
        console.setMinimumSize(min(_CONSOLE_MIN[0], most[0]), min(_CONSOLE_MIN[1], most[1]))
        title_bar = _FRAME[1] - _FRAME[0] // 2
        console.setGeometry(
            area.x + (area.width - width) // 2,
            area.y + title_bar + (most[1] - height) // 2,
            width,
            height,
        )

    def show_widget(self, *, focus: bool = False) -> None:
        self._show("widget", focus)

    def hide(self, surface: str) -> None:
        known = self._known(surface)
        if known == "confirm":
            self._guard.stop()
            card = self._views["confirm"]
            # Before it hides, because only the program in front may choose the next one.
            if card.isVisible() and card.isActiveWindow():
                self._give_focus_back()
        elif known == "overlay":
            self._overlay_timer.stop()
        self._views[known].hide()

    def minimize_console(self) -> None:
        self._views["console"].showMinimized()

    def is_visible(self, surface: str) -> bool:
        """Whether it is on the screen. A minimised console is not."""
        view = self._views[self._known(surface)]
        return view.isVisible() and not view.isMinimized()

    def widget_has_focus(self) -> bool:
        return self._views["widget"].isActiveWindow()

    @Slot()
    def _check_focus(self) -> None:
        focused = self.widget_has_focus()
        if focused != self._had_focus:
            self._had_focus = focused
            self.focus_changed.emit(focused)

    @staticmethod
    def _screen_of_cursor() -> QScreen:
        return QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()

    def _screen_of(self, surface: Surface) -> QScreen:
        middle = self._views[surface].geometry().center()
        return _screen_at(middle.x(), middle.y()) or QGuiApplication.primaryScreen()

    # The widget

    def widget_box(self) -> Box:
        return _box(self._views["widget"].geometry())

    def _put_widget(self, box: Box) -> None:
        if box != self.widget_box():
            self._views["widget"].setGeometry(*box)

    def resize_widget(
        self,
        view: str,
        *,
        bar: int,
        width: float | None,
        height: float | None,
        pin: tuple[float, float] | None,
        anchor: bool,
    ) -> None:
        if view not in VIEWS:
            raise ValueError("Unknown widget size")
        bar = max(MIN_BAR, min(MAX_BAR, bar))
        if view == "compose" and width is not None:
            # What the page measured can only make the bar wider than the user chose.
            width = max(width, bar)
        size = widget_size(view, bar, width, height)
        pinned = _screen_at(*pin) if pin and (anchor or view != "compact") else None
        if pinned is not None:
            place = place_widget(size, _box(pinned.availableGeometry()), pin)
        elif anchor:
            place = place_widget(size, _box(self._screen_of_cursor().availableGeometry()))
        else:
            now = self.widget_box()
            place = place_widget(
                size,
                _box(self._screen_of("widget").availableGeometry()),
                (now.x + now.width / 2, now.y),
            )
        self._put_widget(place)

    def move_widget(self, x: float, y: float) -> tuple[float, float]:
        """Put the point (x, y) of the widget under the cursor. Returns the middle of its top."""
        if not (0 <= x <= 800 and 0 <= y <= 600):
            raise ValueError("Invalid drag point")
        cursor, now = QCursor.pos(), self.widget_box()
        place = place_widget(
            (now.width, now.height),
            _box(self._screen_of_cursor().availableGeometry()),
            (cursor.x() - x + now.width / 2, cursor.y() - y),
        )
        self._put_widget(place)
        return place.x + place.width / 2, place.y

    def _uncover(self, target: Box) -> None:
        """Move the widget off a target. The place that the user chose stays as it was."""
        if not self.is_visible("widget"):
            return
        now = self.widget_box()
        if (
            target.x + target.width < now.x - _CLEAR
            or target.x > now.x + now.width + _CLEAR
            or target.y + target.height < now.y - _CLEAR
            or target.y > now.y + now.height + _CLEAR
        ):
            return
        area = _box(self._screen_of("widget").availableGeometry())
        top = area.y + _CLEAR
        bottom = max(area.y + area.height - now.height - _CLEAR, top)
        middle = target.y + target.height / 2
        is_high = middle < (top + now.height + bottom) / 2
        self._put_widget(now._replace(y=bottom if is_high else top))

    # The approval card

    def show_card(self, height: int = CARD[1]) -> None:
        card = self._views["confirm"]
        beside: Box | None = None
        if self.is_visible("widget"):
            beside = self.widget_box()
            screen = self._screen_of("widget")
        elif self.is_visible("console"):
            screen = self._screen_of("console")
        else:
            screen = self._screen_of_cursor()
        if _has_real_windows() and not card.isActiveWindow():
            self._before_card = _user32.GetForegroundWindow() or 0
        card.setGeometry(*place_card(_box(screen.availableGeometry()), beside, height))
        self._guard.start()
        # Otherwise text typed into another program would land on it.
        self._show("confirm", focus=QApplication.activeWindow() is not None)

    def card_is_armed(self) -> bool:
        return self._guard.armed and self._views["confirm"].isVisible()

    def _give_focus_back(self) -> None:
        before, self._before_card = self._before_card, 0
        if before and _has_real_windows():
            _user32.SetForegroundWindow(before)

    # The overlay

    def _show_overlay(self, box: Box, seconds: float) -> None:
        self._views["overlay"].setGeometry(*box)
        self._show("overlay", focus=False)
        # Starting it again also cancels the end of what was shown before.
        self._overlay_timer.start(round(seconds * 1000))

    def show_target(self, target: Box, seconds: float) -> None:
        self._uncover(target)
        self._show_overlay(place_reticle(target), seconds)

    def show_label(self, seconds: float = 3.5) -> None:
        area = _box(self._screen_of_cursor().availableGeometry())
        width, height = LABEL
        middle = Box(
            area.x + (area.width - width) // 2, area.y + (area.height - height) // 2, width, height
        )
        self._show_overlay(middle, seconds)

    # The rest

    def set_theme(self, theme: str) -> bool:
        if theme not in _SCHEMES:
            raise ValueError(f"Unknown theme: {theme}")
        hints = QGuiApplication.styleHints()
        # This also gives the console a title bar of that colour.
        hints.setColorScheme(_SCHEMES[theme])
        is_dark = theme == "dark" or (
            theme == "system" and hints.colorScheme() == Qt.ColorScheme.Dark
        )
        self._pages["console"].setBackgroundColor(_DARK if is_dark else _LIGHT)
        return is_dark

    @Slot()
    def _paint_console(self) -> None:
        is_dark = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        self._pages["console"].setBackgroundColor(_DARK if is_dark else _LIGHT)

    def is_protected(self) -> bool:
        """Whether Windows agreed to keep every window out of screenshots and recordings."""
        return self._protect and not self._unprotected

    def _mark(self, surface: Surface) -> None:
        view = self._views.get(surface)
        if self._closed or view is None or view.windowHandle() is None:
            return
        handle = int(view.winId())
        # Keeps every tool of Jarvis away from its own card and settings.
        win32.mark_as_jarvis(handle)
        if self._protect and _has_real_windows():
            if _user32.SetWindowDisplayAffinity(handle, _EXCLUDE_FROM_CAPTURE):
                self._unprotected.discard(surface)
            else:
                self._unprotected.add(surface)

    def _page_died(self, surface: Surface) -> None:
        if self._closed:
            return
        self._forget_calls(surface)
        if surface == "confirm":
            self.hide("confirm")
        now = time.monotonic()
        recent = [then for then in self._deaths[surface] if now - then < _RELOAD_WINDOW_S]
        self._deaths[surface] = [*recent, now]
        if len(recent) < _MAX_RELOADS:
            page = self._pages[surface]
            QTimer.singleShot(_RELOAD_MS, page, lambda: page.load(page.home))
        self.died.emit(surface)

    @Slot(QWebEngineDownloadRequest)
    def _refuse_download(self, download: QWebEngineDownloadRequest) -> None:
        download.cancel()

    def close(self) -> None:
        """Remove the windows. Call it before the application quits, which they would refuse."""
        if self._closed:
            return
        self._closed = True
        self._overlay_timer.stop()
        self._guard.stop()
        self._calls.clear()
        QGuiApplication.styleHints().colorSchemeChanged.disconnect(self._paint_console)
        # Now and in this order, because a page must be gone before its profile.
        for view in self._views.values():
            view.hide()
            shiboken6.delete(view)
        shiboken6.delete(self._profile)
