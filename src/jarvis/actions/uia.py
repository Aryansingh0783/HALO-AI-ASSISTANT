"""What Windows UI Automation says about the controls of other programs, and using one of them."""

import re
import threading
import time
from _ctypes import COMError
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from functools import cache, reduce
from queue import SimpleQueue
from typing import Any

import comtypes
import comtypes.client
import numpy as np
from pydantic import BaseModel

from jarvis.actions import ocr, win32
from jarvis.actions.text import one_line
from jarvis.safety.audit import contains_secret

_BUTTON, _EDIT, _COMBO_BOX, _DOCUMENT = 50000, 50004, 50003, 50030
_TEXT_KINDS = (_EDIT, _COMBO_BOX, _DOCUMENT)
_ROLES = {
    _BUTTON: "button",
    50002: "check box",
    _COMBO_BOX: "drop-down list",
    _EDIT: "text field",
    50005: "link",
    50007: "list item",
    50011: "menu item",
    50013: "option",
    50015: "slider",
    50019: "tab",
    50024: "tree item",
    50031: "button",
    _DOCUMENT: "text area",
}
# Listed even without a name.
_UNNAMED_ROLES = {"check box", "drop-down list", "text field", "text area"}
_KIND, _NAME, _IS_ENABLED, _IS_PASSWORD, _IS_OFFSCREEN = 30003, 30005, 30010, 30019, 30022
_HAS_TEXT, _HAS_VALUE, _VALUE, _IS_READ_ONLY = 30040, 30043, 30045, 30046
_HAS_INVOKE, _HAS_SELECT, _HAS_TOGGLE = 30031, 30036, 30041
_IS_SELECTED, _TOGGLE_STATE, _ARIA_PROPERTIES = 30079, 30086, 30102
_CLASS_NAME, _BOUNDS = 30012, 30001
_ELEMENT_ID, _ARIA_ROLE, _LANDMARK, _MAIN = 30011, 30101, 30157, 80002
_CHILDREN, _DESCENDANTS = 2, 4
_CACHED = (
    *(_KIND, _NAME, _IS_PASSWORD, _CLASS_NAME, _BOUNDS, _HAS_TEXT, _HAS_VALUE, _IS_READ_ONLY),
    *(_HAS_INVOKE, _HAS_SELECT, _HAS_TOGGLE, _IS_SELECTED, _TOGGLE_STATE, _ARIA_PROPERTIES),
)
# How to press a control, best first: (is it possible, pattern, interface, method).
_PRESSES = (
    (_HAS_INVOKE, 10000, "IUIAutomationInvokePattern", "Invoke"),
    (_HAS_TOGGLE, 10015, "IUIAutomationTogglePattern", "Toggle"),
    (_HAS_SELECT, 10010, "IUIAutomationSelectionItemPattern", "Select"),
)
_VALUE_PATTERN = 10002
_TOGGLE_STATES = {0: "off", 1: "on", 2: "partly on"}
_TERMINAL = re.compile("xterm|terminal", re.I)
_CHROMIUM_CLASS = re.compile("Chrome_WidgetWin")
_PRIVATE_FIELD = re.compile(
    r"passw|passphrase|passcode|\bpin\b|\bcv[cv]\d?\b|card number|security code|one.time"
    r"|verification code|\biban\b|account number|social security|\bssn\b|api.?key|token|secret",
    re.I,
)
_LONG_NUMBER = re.compile(r"(?:\d[ -]?){12,}")
_TIMEOUT_MS = 1000
_HIDDEN = "(hidden, because it may be private)"
_HIDDEN_NAME = "(hidden, because it may hold a secret)"

# The role of text that was recognised in the picture of a window, which may be a button or not.
TEXT = "text"
MAX_CONTROLS = 80
_MAX_TEXTS = 120
_PAGELESS_S = 60.0
# On a scale of 0 to 255.
_SAME_SHADE = 8
_OTHER_SHADE = 24
_MARGIN_PX = 3
_HOVER_PX = 14
# A blinking cursor or a clock is less than this part of a window.
_CHANGED_SHARE = 0.0005
_MAX_ELEMENTS = 2000
_MAX_PAGES = 10
_MAX_DOCUMENTS = 50
_VIDEO_PAGE = "https://www.youtube.com/watch?"
_SPOTIFY_PAGE = "https://open.spotify.com/"
_PLAY_BUTTON = "ytp-play-button"
_MAX_TEXT = 80
_MIN_SIZE_PX = 4
_READ_S = 1.5
_READ_TEXT_S = 1.5
_SPARE_S = 0.5
_ACT_S = 2.5
# Chromium describes a page only after somebody asked for it.
_PAGE_READY_S = 0.7
_POLL_S = 0.1
_SHOWN_S = 0.5


class FocusedField(BaseModel):
    editable: bool
    password: bool
    terminal: bool = False
    # A key could press it, as Space does with a button.
    pressable: bool = False
    name: str = ""


class Control(BaseModel):
    """One control as it was when it was read. The rectangle is in physical screen pixels."""

    # Only valid until the next reading.
    handle: int
    role: str
    name: str
    x: int
    y: int
    width: int
    height: int
    # What a text field holds, cut, or a note if it may be private.
    value: str = ""
    # Such as "on" for a check box or "selected" for a tab.
    state: str = ""
    editable: bool = False
    multiline: bool = False
    password: bool = False
    # Whether its whole text can be set at once.
    settable: bool = False
    # Whether it holds text already. True if that is not known.
    filled: bool = False

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.width // 2, self.y + self.height // 2


class Reading(BaseModel):
    controls: list[Control]
    # Whether the window has more controls than were read.
    more: bool = False


class Player(BaseModel):
    """The player of a web page, found by marks that are the same in every language."""

    address: str
    # None if the page does not tell, or while it loads.
    playing: bool | None = None
    button: Control | None = None


def _connect() -> Any:
    module = comtypes.client.GetModule("UIAutomationCore.dll")
    client = comtypes.client.CreateObject(module.CUIAutomation8, interface=module.IUIAutomation2)
    # The defaults would let a hung app block Jarvis for 20 seconds.
    client.ConnectionTimeout = client.TransactionTimeout = _TIMEOUT_MS
    return client


@cache
def _automation() -> Any:
    return _connect()


def focused_field() -> FocusedField | None:
    """Describe the control with the keyboard focus, or return None if Windows cannot tell."""
    try:
        element = _automation().GetFocusedElement()
        kind = element.CurrentControlType
        if element.GetCurrentPropertyValue(_HAS_VALUE):
            writable = not element.GetCurrentPropertyValue(_IS_READ_ONLY)
        else:
            writable = bool(element.GetCurrentPropertyValue(_HAS_TEXT))
        # A terminal inside an editor such as VS Code.
        terminal = bool(_TERMINAL.search(f"{element.CurrentClassName} {element.CurrentName}"))
        return FocusedField(
            editable=writable and kind in _TEXT_KINDS and not terminal,
            password=bool(element.CurrentIsPassword),
            terminal=terminal,
            pressable=kind in _ROLES and kind not in _TEXT_KINDS and not terminal,
            name=_short(element.CurrentName),
        )
    except (COMError, OSError, ValueError):
        return None


def chromium_name(window: int) -> str | None:
    """Return the name that a Chromium window gives to screen readers.

    It can end in "(Private)" or "(Incognito)" when the title does not say so. None means that it
    could not be read.
    """
    try:
        client = _automation()
        is_root_view = client.CreatePropertyCondition(_CLASS_NAME, "RootView")
        root = client.ElementFromHandle(window).FindFirst(_CHILDREN, is_root_view)
        return str(root.CurrentName or "") if root else None
    except (COMError, OSError, ValueError):
        return None


def _is_playing(marks: Sequence[str]) -> bool | None:
    """Read the class names of YouTube's player."""
    if "buffering-mode" in marks:
        return None
    # A video that the browser holds back is marked as playing, but also as not started.
    if {"unstarted-mode", "paused-mode", "ended-mode"} & set(marks):
        return False
    return True if "playing-mode" in marks else None


def _short(text: object) -> str:
    line = " ".join(one_line(str(text or "").replace("\r", " ").replace("\n", " ")).split())
    return line if len(line) <= _MAX_TEXT else line[: _MAX_TEXT - 1] + "…"


def _is_private(label: str, value: str) -> bool:
    return bool(
        _PRIVATE_FIELD.search(label) or _LONG_NUMBER.search(value) or contains_secret(value)
    )


def _covers(control: Control, text: ocr.Text) -> bool:
    """Whether the text is only the name of this control, or something that it keeps private."""
    if control.password or control.value == _HIDDEN or control.name == _HIDDEN_NAME:
        return (
            text.x < control.x + control.width
            and control.x < text.x + text.width
            and text.y < control.y + control.height
            and control.y < text.y + text.height
        )
    x, y = text.x + text.width // 2, text.y + text.height // 2
    return (
        control.x <= x < control.x + control.width
        and control.y <= y < control.y + control.height
        and " ".join(text.text.split()).casefold() in control.name.casefold()
    )


@dataclass(frozen=True, slots=True)
class _Look:
    """How a window looked. Only kept in memory, and only the last one."""

    window: int
    left: int
    top: int
    picture: ocr.Picture

    @property
    def shown(self) -> tuple[int, int, ocr.Picture]:
        return self.left, self.top, self.picture

    def _is_like(self, other: "_Look") -> bool:
        return (self.window, self.left, self.top, self.picture.shape) == (
            other.window,
            other.left,
            other.top,
            other.picture.shape,
        )

    def _part(self, control: Control, margin: int) -> tuple[slice, slice]:
        x, y = control.x - self.left, control.y - self.top
        return (
            slice(max(0, y - margin), max(0, y + control.height + margin)),
            slice(max(0, x - margin), max(0, x + control.width + margin)),
        )

    def shows_same(self, before: "_Look", control: Control) -> bool:
        if not self._is_like(before):
            return False
        part = self._part(control, _MARGIN_PX)
        difference = _difference(self.picture[part], before.picture[part])
        # Every pixel counts, because another digit changes only a few.
        return difference.size > 0 and int(difference.max()) <= _SAME_SHADE

    def differs(self, before: "_Look", ignoring: Control | None) -> bool:
        if not self._is_like(before):
            return True
        changed = _difference(self.picture, before.picture) > _OTHER_SHADE
        if ignoring:
            # It lights up under the pointer, also if the click did nothing.
            changed[self._part(ignoring, _HOVER_PX)] = False
        return float(changed.mean()) > _CHANGED_SHARE


def _difference(one: ocr.Picture, other: ocr.Picture) -> ocr.Picture:
    return np.maximum(one, other) - np.minimum(one, other)


def _look_at(window: int) -> _Look | None:
    try:
        return _Look(window, *win32.window_picture(window))
    except OSError:
        return None


class ScreenReader:
    """Reads the controls of a window and uses one of them.

    All of it runs on one thread of its own, because a hung program can block these calls and
    they cannot be interrupted. Every method raises OSError if Windows refuses or takes too long.
    After an error in a method that acts, it is unknown whether the program got the action.
    """

    def __init__(self) -> None:
        self._jobs: SimpleQueue[tuple[Callable[[], Any], Future[Any]]] = SimpleQueue()
        self._free = threading.Lock()
        self._thread: threading.Thread | None = None
        self._client: Any = None
        self._elements: dict[int, Any] = {}
        self._next_handle = 1
        # The last one of each window.
        self._player_buttons: dict[int, int] = {}
        self._look: _Look | None = None
        # Browser windows without a page, so that not every reading waits for one.
        self._pageless: dict[int, float] = {}
        # The picture in which text was recognised, and the handles of that text.
        self._text_look: _Look | None = None
        self._text_handles: set[int] = set()
        self._recognizing: threading.Thread | None = None

    def read(self, window: int, *, text: bool = False) -> Reading:
        """Read the controls and, with `text`, also what else stands in the window."""
        deadline = time.monotonic() + _READ_S
        if not text:
            reading: Reading = self._run(lambda: self._read(window, deadline), _READ_S)
        else:
            last = deadline + _READ_TEXT_S
            reading = self._run(
                lambda: self._read_all(window, deadline, last),
                # Longer than `last`, so that the controls still arrive if the text does not.
                _READ_S + _READ_TEXT_S + _SPARE_S,
            )
        return reading

    def read_player(self, window: int) -> Player | None:
        """Look only for the player of a YouTube video or of Spotify.

        Returns None if the window does not tell which page it shows.
        """
        player: Player | None = self._run(lambda: self._read_player(window), _READ_S)
        return player

    def find_again(self, window: int, control: Control) -> Control | None:
        """Look only at one control of the last reading. Returns None if that does not settle it."""
        found: Control | None = self._run(lambda: self._find_again(window, control), _ACT_S)
        return found

    def has_changed(self, window: int, ignoring: Control | None) -> bool | None:
        """Compare the window with how it looked last. Returns None if that cannot be told."""
        changed: bool | None = self._run(lambda: self._has_changed(window, ignoring), _ACT_S)
        return changed

    def press(self, control: Control) -> bool:
        """Press it without the mouse. Returns False, having done nothing, if it has no way to."""
        return bool(self._run(lambda: self._press(control), _ACT_S))

    def set_text(self, control: Control, text: str) -> bool:
        """Replace the text of a field. Returns whether it then holds exactly that."""
        return bool(self._run(lambda: self._set_text(control, text), _ACT_S))

    def focus(self, control: Control) -> bool:
        """Put the cursor into a field. Returns whether it is there."""
        return bool(self._run(lambda: self._focus(control), _ACT_S))

    def _run(self, job: Callable[[], Any], seconds: float) -> Any:
        if not self._free.acquire(blocking=False):
            raise TimeoutError("a program is still blocking the last request")
        if self._thread is None:
            self._thread = threading.Thread(target=self._work, name="screen reader", daemon=True)
            self._thread.start()
        result: Future[Any] = Future()
        self._jobs.put((job, result))
        try:
            return result.result(seconds)
        except TimeoutError as exc:
            raise TimeoutError("the program took too long to answer") from exc

    def _work(self) -> None:
        connected = False
        while True:
            job, result = self._jobs.get()
            answer: Any = None
            error: BaseException | None = None
            try:
                if not connected:
                    comtypes.CoInitializeEx(  # type: ignore[no-untyped-call]
                        comtypes.COINIT_MULTITHREADED
                    )
                    win32.use_physical_pixels()
                    self._client = _connect()
                    connected = True
                answer = job()
            except (COMError, ValueError) as exc:
                error = OSError(f"UI Automation failed: {type(exc).__name__}")
            except BaseException as exc:
                error = exc
            # First, or the next request could find this one still running.
            self._free.release()
            if error is None:
                result.set_result(answer)
            else:
                result.set_exception(error)

    def _read_all(self, window: int, deadline: float, last: float) -> Reading:
        self._look = self._text_look = look = _look_at(window)
        self._text_handles = set()
        # At the same time as the controls, which can take as long.
        job = self._recognize(look, last) if look else None
        try:
            reading = self._read(window, deadline)
        except COMError:
            # Some programs describe nothing at all.
            self._elements = {}
            reading = Reading(controls=[])
        try:
            if job is None:
                raise OSError("the text in the window could not be read")
            texts = job.result(max(0.0, last - time.monotonic()))
        except OSError:
            if not reading.controls:
                raise
            return reading
        texts = [
            text
            for text in sorted(texts, key=lambda text: (text.y, text.x))
            if any(map(str.isalnum, text.text))
            and not _is_private("", text.text)
            and not any(_covers(control, text) for control in reading.controls)
        ]
        for text in texts[:_MAX_TEXTS]:
            self._next_handle += 1
            self._text_handles.add(self._next_handle)
            reading.controls.append(
                Control(
                    handle=self._next_handle,
                    role=TEXT,
                    name=_short(text.text),
                    x=text.x,
                    y=text.y,
                    width=text.width,
                    height=text.height,
                )
            )
        return Reading(controls=reading.controls, more=reading.more or len(texts) > _MAX_TEXTS)

    def _recognize(self, look: _Look, last: float) -> Future[list[ocr.Text]] | None:
        """Start reading the picture, unless Windows still hangs on an older one."""
        if self._recognizing and self._recognizing.is_alive():
            return None
        found: Future[list[ocr.Text]] = Future()

        def work() -> None:
            try:
                found.set_result(ocr.read_picture(*look.shown, last))
            except BaseException as exc:
                found.set_exception(exc)

        # A daemon, or a hanging one would keep Jarvis from closing.
        self._recognizing = threading.Thread(target=work, name="text recognition", daemon=True)
        self._recognizing.start()
        return found

    def _find_again(self, window: int, control: Control) -> Control | None:
        now = _look_at(window)
        if control.role == TEXT:
            before = self._text_look if control.handle in self._text_handles else None
            if before is None or now is None or not now.shows_same(before, control):
                return None
            self._look = now
            return control
        element = self._elements.get(control.handle)
        if element is None:
            return None
        try:
            fresh = element.BuildUpdatedCache(self._request())
            usable = fresh.GetCurrentPropertyValue(_IS_ENABLED) is not False
            bounds = self._client.ElementFromHandle(window).CurrentBoundingRectangle
            found = self._describe(fresh, bounds)
            if fresh.GetCurrentPropertyValue(_IS_OFFSCREEN) is True:
                return None
        except COMError:
            return None
        if found is None or not usable:
            return None
        self._look = now
        self._elements[control.handle] = fresh
        return found.model_copy(update={"handle": control.handle})

    def _has_changed(self, window: int, ignoring: Control | None) -> bool | None:
        before, now = self._look, _look_at(window)
        if before is None or now is None or before.window != window:
            return None
        return now.differs(before, ignoring)

    def _request(self) -> Any:
        request = self._client.CreateCacheRequest()
        for number in _CACHED:
            request.AddProperty(number)
        return request

    def _read(self, window: int, deadline: float) -> Reading:
        client = self._client
        request = self._request()
        kinds = [client.CreatePropertyCondition(_KIND, kind) for kind in _ROLES]
        condition = reduce(
            client.CreateAndCondition,
            [
                reduce(client.CreateOrCondition, kinds),
                client.CreatePropertyCondition(_IS_ENABLED, True),
                client.CreatePropertyCondition(_IS_OFFSCREEN, False),
            ],
        )
        root = client.ElementFromHandle(window)
        is_chromium = bool(_CHROMIUM_CLASS.match(str(root.CurrentClassName or "")))
        page_deadline = min(deadline, time.monotonic() + _PAGE_READY_S)
        while True:
            found = root.FindAllBuildCache(_DESCENDANTS, condition, request)
            elements = [found.GetElement(i) for i in range(min(found.Length, _MAX_ELEMENTS))]
            has_page = any(e.GetCachedPropertyValue(_KIND) == _DOCUMENT for e in elements)
            if has_page:
                self._pageless.pop(window, None)
            waited = time.monotonic() - self._pageless.get(window, -_PAGELESS_S) < _PAGELESS_S
            if has_page or not is_chromium or waited:
                break
            if time.monotonic() + _POLL_S > page_deadline:
                self._pageless[window] = time.monotonic()
                break
            time.sleep(_POLL_S)
        bounds = root.CurrentBoundingRectangle
        self._elements = {}
        controls: list[Control] = []
        seen: set[tuple[int, int, int, int]] = set()
        more = found.Length > _MAX_ELEMENTS
        for element in elements:
            if len(controls) == MAX_CONTROLS or time.monotonic() > deadline:
                more = True
                break
            control = self._describe(element, bounds)
            if control is None:
                continue
            place = (control.x, control.y, control.width, control.height)
            if place not in seen:
                seen.add(place)
                self._elements[control.handle] = element
                controls.append(control)
        return Reading(controls=controls, more=more)

    def _read_player(self, window: int) -> Player | None:
        is_a = self._client.CreatePropertyCondition
        root = self._client.ElementFromHandle(window)
        # Some browsers also list the tabs in the background.
        shown = self._client.CreateAndCondition(is_a(_KIND, _DOCUMENT), is_a(_IS_OFFSCREEN, False))
        found = root.FindAll(_DESCENDANTS, shown)
        documents = [found.GetElement(i) for i in range(min(found.Length, _MAX_DOCUMENTS))]
        title = win32.window_title(window)

        def is_behind(page: Any) -> bool:
            # The window is named after the page of the tab in front.
            name = str(page.GetCurrentPropertyValue(_NAME) or "")
            return not name or not title.startswith(name)

        other = None
        for page in sorted(documents, key=is_behind)[:_MAX_PAGES]:
            address = str(page.GetCurrentPropertyValue(_VALUE) or "")
            if address.startswith(_VIDEO_PAGE):
                player = page.FindFirst(_DESCENDANTS, is_a(_ELEMENT_ID, "movie_player"))
                if not player:
                    return Player(address=address)
                marks = str(player.CurrentClassName or "").split()
                button = self._first_button(window, player, _PLAY_BUTTON)
                return Player(address=address, playing=_is_playing(marks), button=button)
            if address.startswith(_SPOTIFY_PAGE):
                area = page.FindFirst(_DESCENDANTS, is_a(_LANDMARK, _MAIN))
                # The first round button of a search plays the best match. Others open its page
                # or a menu. Above a list there can be more, so there it is the first song's.
                is_search = "/search/" in address
                if area and not is_search:
                    area = self._first_song(area)
                button = self._first_button(window, area, is_round=is_search) if area else None
                return Player(address=address, button=button)
            if address.startswith(("https://", "http://")):
                other = other or Player(address=address)
        return other

    def _first_song(self, area: Any) -> Any:
        is_a = self._client.CreatePropertyCondition
        rows = area.FindAll(_DESCENDANTS, is_a(_ARIA_ROLE, "row"))
        for index in range(min(rows.Length, _MAX_PAGES)):
            row = rows.GetElement(index)
            if row.FindFirst(_DESCENDANTS, is_a(_KIND, _BUTTON)):
                return row
        return None

    def _first_button(
        self, window: int, area: Any, mark: str = "", *, is_round: bool = False
    ) -> Control | None:
        is_button = self._client.CreatePropertyCondition(_KIND, _BUTTON)
        found = area.FindAllBuildCache(_DESCENDANTS, is_button, self._request())
        for index in range(min(found.Length, _MAX_ELEMENTS)):
            element = found.GetElement(index)
            if mark and mark not in str(element.GetCachedPropertyValue(_CLASS_NAME)).split():
                continue
            box = element.CachedBoundingRectangle
            width, height = box.right - box.left, box.bottom - box.top
            if is_round and not (width > 0 and abs(width - height) <= 2):
                continue
            self._next_handle += 1
            self._elements.pop(self._player_buttons.get(window, 0), None)
            self._player_buttons[window] = self._next_handle
            self._elements[self._next_handle] = element
            return Control(
                handle=self._next_handle,
                role="button",
                name=_short(element.GetCachedPropertyValue(_NAME)),
                x=box.left,
                y=box.top,
                width=width,
                height=height,
            )
        return None

    def _describe(self, element: Any, bounds: Any) -> Control | None:
        """Return None for what nobody can see or use."""
        cached = element.GetCachedPropertyValue
        kind = cached(_KIND)
        role = _ROLES.get(kind)
        box = element.CachedBoundingRectangle
        width, height = box.right - box.left, box.bottom - box.top
        x, y = box.left + width // 2, box.top + height // 2
        if role is None or min(width, height) < _MIN_SIZE_PX:
            return None
        if not (bounds.left <= x < bounds.right and bounds.top <= y < bounds.bottom):
            return None
        place = {"x": box.left, "y": box.top, "width": width, "height": height}
        self._next_handle += 1
        handle = self._next_handle
        # Also if Windows cannot tell. The name is not passed on, in case it holds the password.
        if cached(_IS_PASSWORD) not in (False, 0):
            return Control(
                handle=handle, role="password field", name="Password", password=True, **place
            )
        full_name = str(cached(_NAME) or "")
        name = _short(full_name)
        if not name and role not in _UNNAMED_ROLES:
            return None
        if contains_secret(full_name):
            name = _HIDDEN_NAME
        control = Control(handle=handle, role=role, name=name or f"unnamed {role}", **place)
        if cached(_HAS_TOGGLE):
            control.state = _TOGGLE_STATES.get(cached(_TOGGLE_STATE), "")
        elif cached(_HAS_SELECT) and cached(_IS_SELECTED):
            control.state = "selected"
        if kind not in _TEXT_KINDS:
            return control
        has_value = bool(cached(_HAS_VALUE))
        control.settable = has_value and not cached(_IS_READ_ONLY)
        terminal = _TERMINAL.search(f"{cached(_CLASS_NAME)} {full_name}")
        control.editable = not terminal and (
            control.settable or (not has_value and bool(cached(_HAS_TEXT)))
        )
        # A whole web page or a text that cannot be changed is not a control.
        if kind == _DOCUMENT and not control.editable:
            return None
        control.multiline = kind == _DOCUMENT or "multiline=true" in str(cached(_ARIA_PROPERTIES))
        control.filled = True
        if has_value:
            # Not part of the cached request, which would fetch the text of password fields too.
            value = str(element.GetCurrentPropertyValue(_VALUE) or "")
            control.filled = bool(value)
            private = value and _is_private(full_name, value)
            control.value = _HIDDEN if private else _short(value)
        return control

    def _element(self, control: Control) -> Any:
        if control.handle not in self._elements:
            raise OSError("that control belongs to an earlier reading")
        return self._elements[control.handle]

    def _pattern(self, element: Any, number: int, interface: str) -> Any:
        module = comtypes.client.GetModule("UIAutomationCore.dll")
        return element.GetCurrentPattern(number).QueryInterface(getattr(module, interface))

    def _press(self, control: Control) -> bool:
        element = self._element(control)
        for available, number, interface, method in _PRESSES:
            if element.GetCachedPropertyValue(available):
                getattr(self._pattern(element, number, interface), method)()
                return True
        return False

    def _set_text(self, control: Control, text: str) -> bool:
        element = self._element(control)
        self._pattern(element, _VALUE_PATTERN, "IUIAutomationValuePattern").SetValue(text)

        def holds_it() -> bool:
            value = str(element.GetCurrentPropertyValue(_VALUE) or "")
            return value.replace("\r\n", "\n").replace("\r", "\n") == text

        return self._soon(holds_it)

    def _focus(self, control: Control) -> bool:
        element = self._element(control)
        element.SetFocus()
        return self._soon(
            lambda: bool(self._client.CompareElements(element, self._client.GetFocusedElement()))
        )

    def _soon(self, check: Callable[[], bool]) -> bool:
        deadline = time.monotonic() + _SHOWN_S
        while not check():
            if time.monotonic() > deadline:
                return False
            time.sleep(0.02)
        return True


screen_reader = ScreenReader()
