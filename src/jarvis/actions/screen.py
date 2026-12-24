"""Seeing the controls of the window in front, and using one of them."""

import hashlib
import json
import math
import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal, get_args

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from jarvis.actions.apps import AppList
from jarvis.actions.desktop import (
    ELEVATED,
    WindowRef,
    _is_terminal,
    _MouseWatch,
    _resolver,
    _window_of,
    is_launcher,
    is_off_limits,
    takes_commands,
)
from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.system import NoParams
from jarvis.actions.text import is_plain_line
from jarvis.actions.uia import TEXT, Control
from jarvis.actions.windows import OSBackend, PlainKey, Shortcut, WindowInfo
from jarvis.safety.policy import Refusal, RiskTier

_CREDENTIAL_APPS = re.compile(r"(credentialuibroker|consent|logonui|lockapp)\.exe")
_CREDENTIAL_CLASSES = frozenset({"Credential Dialog Xaml Host"})
# Also the title of the Windows settings for virus and account protection.
_CREDENTIAL_TITLES = frozenset({"windows security"})
_TABBED_APPS = re.compile(
    r"(chrome|msedge|firefox|brave|opera|vivaldi|arc|chromium|zen|explorer)\.exe"
)

SafeShortcut = Literal[
    "page_up",
    "page_down",
    "home",
    "end",
    "copy",
    "find",
    "escape",
    "next_tab",
    "previous_tab",
    "back",
    "forward",
]
ChangingShortcut = Literal["undo", "redo", "refresh", "new_tab"]
# In other programs these keys can mean something else, such as running a program with F5.
_ONLY_WITH_TABS = frozenset({"next_tab", "previous_tab", "back", "forward", "refresh", "new_tab"})

_SAME_PLACE_PX = 2
# Recognised text jumps a little when something near it changes.
_SAME_TEXT_PX = 10
_KEYS_RELEASED_S = 2.0
_UNCOVERED_S = 0.5
_POLL_S = 0.02
# Some programs drop characters that come faster.
_KEY_GAP_S = 0.01
_CHANGE_WAITS_S = (0.1, 0.1, 0.2, 0.3, 0.4)
_NOT = re.compile(r"\b(?:don.?t|do not|not|never|without|cancel|no|un\w+)\b", re.I)
_OLD = "that list of controls is out of date, so read the screen again"


class Target(BaseModel):
    """What an action is about to touch, in physical screen pixels."""

    x: int
    y: int
    width: int
    height: int
    label: str


class SnapshotRef(BaseModel):
    """What approval shows of a reading: the exact window that it was taken from."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    app: str
    title: str


@dataclass(frozen=True, slots=True)
class _Snapshot:
    ref: SnapshotRef
    window: WindowRef
    controls: list[Control]
    # The names as listed, with a count where several look the same.
    labels: list[str]


def _identity(controls: list[Control]) -> list[tuple[str, str, str, str]]:
    return [(c.role, c.name, c.value, c.state) for c in controls]


def _labels(controls: list[Control]) -> list[str]:
    total = Counter((c.role, c.name) for c in controls)
    used: Counter[tuple[str, str]] = Counter()
    labels = []
    for control in controls:
        key = control.role, control.name
        used[key] += 1
        same = f" ({used[key]} of {total[key]})" if total[key] > 1 else ""
        labels.append(control.name + same)
    return labels


def _squash(text: str) -> str:
    return " ".join(text.split()).casefold()


def _shows_text(controls: list[Control]) -> bool:
    return any(control.role == TEXT for control in controls)


def _is_same(old: Control, new: Control) -> bool:
    if old.role == TEXT:
        moved = math.dist(old.center, new.center)
        return (old.role, old.name) == (new.role, new.name) and moved <= _SAME_TEXT_PX
    return (old.role, old.name, old.state) == (new.role, new.name, new.state) and all(
        abs(a - b) <= _SAME_PLACE_PX
        for a, b in (
            (old.x, new.x),
            (old.y, new.y),
            (old.width, new.width),
            (old.height, new.height),
        )
    )


def _ref(window: WindowInfo) -> WindowRef:
    return WindowRef(id=window.id, app=window.app, title=window.title)


def _stop(reason: str) -> Refusal:
    return Refusal(f"Nothing was done, because {reason}.")


class _Screen:
    """The last reading, and the checks around every action on it."""

    def __init__(
        self,
        backend: OSBackend,
        cancelled: Callable[[], bool],
        on_target: Callable[[Target], None],
    ) -> None:
        self.backend = backend
        self.cancelled = cancelled
        self._on_target = on_target
        self.snapshot: _Snapshot | None = None

    def allow(self, window: WindowInfo, *, acting: bool) -> None:
        """Raise Refusal if this window must not be read, or not be used."""
        if is_off_limits(window):
            raise Refusal("private browser windows and password managers are off limits")
        if not window.unlimited and (
            _CREDENTIAL_APPS.fullmatch(window.app)
            or window.window_class in _CREDENTIAL_CLASSES
            or _squash(window.title) in _CREDENTIAL_TITLES
        ):
            raise Refusal("sign-in and security windows are off limits")
        if self.backend.is_elevated(window.id):
            raise Refusal(ELEVATED)
        if acting and _is_terminal(window):
            raise Refusal("using a terminal is not allowed")
        if acting and is_launcher(window):
            raise Refusal("Run, Start, search and Task Manager are off limits")

    def front(self, *, acting: bool = False) -> WindowInfo:
        active = self.backend.active_window()
        for window in self.backend.windows():
            if window.id == active:
                self.allow(window, acting=acting)
                return window
        raise Refusal("no window is open that could be used")

    def read(self) -> tuple[_Snapshot, bool]:
        """Return a new reading, and whether the window has more controls."""
        self.snapshot = None
        window = self.front()
        reading = self.backend.read_controls(window.id, text=True)
        # The user may have opened something else in the meantime.
        self.allow(_window_of(self.backend, _ref(window)), acting=False)
        content = [window.id, window.app, window.title, _identity(reading.controls)]
        # Made from the content, so that a refused action keeps its exact arguments, and is not
        # asked about again, after the same screen was read once more.
        name = hashlib.sha256(json.dumps(content).encode()).hexdigest()[:6]
        self.snapshot = _Snapshot(
            ref=SnapshotRef(id=name, app=window.app, title=window.title),
            window=_ref(window),
            controls=reading.controls,
            labels=_labels(reading.controls),
        )
        return self.snapshot, reading.more

    def resolve(self, value: object) -> SnapshotRef:
        current = self.snapshot.ref if self.snapshot else None
        if isinstance(value, dict):
            value = SnapshotRef.model_validate(value)
        elif isinstance(value, str | int) and current and str(value).strip() == current.id:
            value = current
        if current is None or value != current:
            raise ValueError(_OLD)
        return current

    def control(self, ref: SnapshotRef, number: int) -> tuple[_Snapshot, Control, str]:
        snapshot = self.snapshot
        if snapshot is None or snapshot.ref != ref:
            raise Refusal(_OLD)
        if not 1 <= number <= len(snapshot.controls):
            raise Refusal(f"there is no control number {number}")
        return snapshot, snapshot.controls[number - 1], snapshot.labels[number - 1]

    def _wait_until(self, ready: Callable[[], bool], seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while not ready():
            if self.cancelled() or time.monotonic() > deadline:
                return False
            time.sleep(_POLL_S)
        return True

    def take_window(self, ref: WindowRef) -> WindowInfo:
        """Return the window once it is in front and the user's hands are off."""
        # The click or key that approved this may still be down.
        if not self._wait_until(lambda: not self.backend.is_input_active(), _KEYS_RELEASED_S):
            raise _stop("a key or mouse button was held down")
        window = _window_of(self.backend, ref)
        self.allow(window, acting=True)
        if self.backend.active_window() != window.id:
            raise _stop("another window came to the front")
        if self.backend.foreground_window() != window.id and not self.backend.focus_window(
            window.id
        ):
            raise _stop(f"{window.title} did not come to the front")
        return window

    def obstacle(self, window: WindowInfo, place: tuple[int, int] | None = None) -> str | None:
        """Return why the action must not go on: the user or another window is in the way."""
        if self.cancelled():
            return "it was cancelled"
        if self.backend.is_input_active():
            return "a key or mouse button was pressed"
        if self.backend.is_pointer_in_corner():
            return "the mouse pointer is in a corner of the screen"
        if self.backend.foreground_window() != window.id:
            return "another window came to the front"
        if place and self.backend.window_at(*place) != window.id:
            return "another window covers that place"
        return None

    def require_clear(self, window: WindowInfo, place: tuple[int, int] | None = None) -> None:
        """Raise Refusal if anything is in the way. Checked last."""
        if reason := self.obstacle(window, place):
            raise _stop(reason)

    def type_line(self, window: WindowInfo, text: str) -> ActionResult:
        """Type into the selected field. Everything is checked again before every character."""
        mouse = _MouseWatch(self.backend, self.cancelled)
        typed = 0
        while True:
            reason = mouse.wait_until_still()
            # Read first, because it can take a while and the rest could change in the meantime.
            field = self.backend.focused_field()
            reason = reason or self.obstacle(window)
            if field is not None and field.password:
                reason = reason or "a password field is selected"
            elif field is None or not field.editable:
                reason = reason or "no text field is selected"
            if reason is None:
                try:
                    self.backend.type_character(text[typed])
                except OSError:
                    reason = "Windows refused the next one"
            if reason:
                return ActionResult(
                    ok=False,
                    message=f"Typed {typed} of {len(text)} characters into {window.title}, "
                    f"then stopped because {reason}.",
                )
            typed += 1
            if typed == len(text):
                return ActionResult(
                    ok=True, message=f"Typed {typed} characters into {window.title}."
                )
            time.sleep(_KEY_GAP_S)

    def _find(
        self, window: WindowInfo, old: Control, last: Control | None = None
    ) -> tuple[Control, list[Control]]:
        """Return the control as it is now. `last` is where it was found the last time."""
        again = self.backend.find_again(window.id, last or old)
        if again and self.snapshot and _is_same(old, again):
            return again, self.snapshot.controls
        controls = self.backend.read_controls(window.id, text=old.role == TEXT).controls
        for control in controls:
            if _is_same(old, control):
                return control, controls
        raise _stop("that control has moved or changed, so read the screen again")

    def aim(self, ref: SnapshotRef, number: int) -> tuple[WindowInfo, Control, str, list[Control]]:
        """Find the control again, mark it, and make sure that nothing is in the way."""
        snapshot, old, label = self.control(ref, number)
        window = self.take_window(snapshot.window)
        mouse = _MouseWatch(self.backend, self.cancelled)
        found, _ = self._find(window, old)
        self._on_target(
            Target(x=found.x, y=found.y, width=found.width, height=found.height, label=label)
        )
        # The Jarvis bar moves out of the way of what is marked.
        self._wait_until(lambda: self.backend.window_at(*found.center) == window.id, _UNCOVERED_S)
        if reason := mouse.wait_until_still():
            raise _stop(reason)
        window = _window_of(self.backend, snapshot.window)
        found, controls = self._find(window, old, found)
        self.require_clear(window, found.center)
        return window, found, label, controls

    def change_since(self, window: WindowInfo, target: Control, before: list[Control]) -> str:
        """Say what the user can see of an action, as far as Jarvis can tell."""
        unread = False
        compares_pictures = True
        for turn, wait in enumerate(_CHANGE_WAITS_S, start=1):
            if self.cancelled():
                return "Jarvis did not check what changed."
            time.sleep(wait)
            windows = {w.id: w for w in self.backend.windows()}
            now = windows.get(window.id)
            if now is None:
                return "That window is closed now."
            front = windows.get(self.backend.active_window() or 0)
            if front and front.id != window.id:
                name = "Another window" if is_off_limits(front) else front.title
                return f"{name} is in front now."
            if now.title != window.title:
                if is_off_limits(now):
                    return "The window changed."
                return f"The window is now called {now.title}."
            try:
                looks_different = (
                    self.backend.has_changed(window.id, target if target.role == TEXT else None)
                    if compares_pictures
                    else None
                )
                if looks_different:
                    return "Something in the window changed."
                # The reading below replaces the picture from before the click.
                compares_pictures = looks_different is not None
                # A tick in a check box is too small for that, so the last look reads it all.
                if compares_pictures and turn < len(_CHANGE_WAITS_S):
                    continue
                after = self.backend.read_controls(window.id, text=_shows_text(before)).controls
            except OSError:
                unread = True
                continue
            unread = False
            if _identity(after) != _identity(before):
                return "Something in the window changed."
        return "Jarvis could not check what changed." if unread else "Nothing visible changed."


def _listed(snapshot: _Snapshot, more: bool) -> ActionResult:
    controls: list[Any] = []
    texts: list[Any] = []
    for number, (control, label) in enumerate(
        zip(snapshot.controls, snapshot.labels, strict=True), start=1
    ):
        if control.role == TEXT:
            texts.append([number, label])
            continue
        row: dict[str, Any] = {"number": number, "role": control.role, "name": label}
        if control.value:
            row["value"] = control.value
        if control.state:
            row["state"] = control.state
        controls.append(row)
    count = "1 control" if len(controls) == 1 else f"{len(controls)} controls"
    count += f" and {len(texts)} pieces of text" if texts else ""
    rest = " There are more, which were left out." if more else ""
    return ActionResult(
        ok=True,
        message=f"Found {count} in {snapshot.ref.title}.{rest}",
        data={
            "snapshot": snapshot.ref.id,
            "app": snapshot.ref.app,
            "title": snapshot.ref.title,
            "controls": controls,
            "text": texts,
        },
    )


def _read_screen_spec(screen: _Screen) -> ToolSpec[Any]:
    def run(_: NoParams) -> ActionResult:
        return _listed(*screen.read())

    return ToolSpec(
        name="read_screen",
        description=(
            "Read the window in front: its app, title and a numbered list of the buttons, links, "
            "fields and other controls that show. The list called text has the number and words "
            "of everything else there, which can be clicked too. Needed before click_control and "
            "fill_control."
        ),
        params=NoParams,
        tier=RiskTier.READ,
        handler=run,
        outside_text=True,
    )


def _control_params(screen: _Screen) -> type[ToolParams]:
    class ControlParams(ToolParams):
        snapshot: Annotated[
            SnapshotRef, BeforeValidator(screen.resolve, json_schema_input_type=str)
        ] = Field(description="The snapshot id that read_screen returned last.")
        number: int = Field(ge=1, description="Number of the control in that list.")
        name: str = Field(description="Name of the control, exactly as in that list.")

        @field_validator("name")
        @classmethod
        def _match_number(cls, value: str, info: ValidationInfo) -> str:
            if not {"snapshot", "number"} <= info.data.keys():
                return value
            _, control, label = screen.control(info.data["snapshot"], info.data["number"])
            shown = f"{label}, now {control.state}" if control.state else label
            if _squash(value) not in {_squash(shown), _squash(label), _squash(control.name)}:
                raise ValueError(f"control {info.data['number']} is called {label}")
            # Approval shows the full one, with "2 of 3" where the name alone is not enough.
            return shown

        @field_validator("snapshot")
        @classmethod
        def _require_usable(cls, value: SnapshotRef) -> SnapshotRef:
            if screen.snapshot:
                screen.allow(_window_of(screen.backend, screen.snapshot.window), acting=True)
            return value

    return ControlParams


def _click(screen: _Screen, ref: SnapshotRef, number: int) -> ActionResult:
    window, control, label, before = screen.aim(ref, number)
    backend = screen.backend
    try:
        if control.role == TEXT or not backend.press_control(control):
            screen.require_clear(window, control.center)
            backend.click(*control.center)
    except OSError:
        # Never tried another way, or it could be pressed twice.
        return ActionResult(
            ok=False,
            message=f"Windows did not confirm the click on {label} in {window.title}. "
            "It may still have worked, so look before trying again.",
        )
    change = screen.change_since(window, control, before)
    return ActionResult(ok=True, message=f"Clicked {label} in {window.title}. {change}")


def plain_name(name: str) -> str:
    """Return a name as somebody would say it, without marks at the end of its words."""
    return " ".join(re.sub(r"[.,!?…]+(?=\s|$)", "", name.casefold()).split())


def _bare_name(label: str) -> str:
    """The name without the count that `_labels` adds."""
    return plain_name(re.sub(r" \(\d+ of \d+\)$", "", label))


def find_named(
    controls: Sequence[tuple[int, str]], texts: Sequence[tuple[int, str]], name: str
) -> list[tuple[int, str]]:
    """Return what has this name, or else what begins with it. Controls come before text."""
    return (
        [c for c in (*controls, *texts) if name != _bare_name(c[1]) and plain_name(c[1]) == name]
        or [c for c in controls if _bare_name(c[1]) == name]
        or [t for t in texts if _bare_name(t[1]) == name]
        or [c for c in controls if f"{plain_name(c[1])} ".startswith(f"{name} ")]
        or [t for t in texts if f"{plain_name(t[1])} ".startswith(f"{name} ")]
    )


def _click_spec(screen: _Screen, apps: AppList) -> ToolSpec[Any]:
    resolve: Any = _resolver(screen.backend, apps).func

    class ClickParams(ToolParams):
        name: str = Field(
            min_length=1, max_length=200, description="The words on the button, link or item."
        )
        window: Annotated[
            WindowRef | None,
            BeforeValidator(
                lambda value: resolve(value) if value else None, json_schema_input_type=str
            ),
        ] = Field(
            default=None,
            description="Part of the title or app name of the window. Leave it out for the one "
            "in front.",
        )

    def run(params: Any) -> ActionResult:
        if params.window is not None:
            window = _window_of(screen.backend, params.window)
            if not screen.backend.focus_window(window.id):
                raise _stop(f"{window.title} did not come to the front")
        snapshot, more = screen.read()
        names = list(enumerate(snapshot.labels, start=1))
        controls = [n for n in names if snapshot.controls[n[0] - 1].role != TEXT]
        texts = [n for n in names if snapshot.controls[n[0] - 1].role == TEXT]
        wanted = plain_name(params.name)
        found = find_named(controls, texts, wanted) or [
            n for n in names if f" {wanted} " in f" {plain_name(n[1])} "
        ]
        # "Don't save" is not what "save" means.
        is_opposite = found and _NOT.search(found[0][1]) and not _NOT.search(params.name)
        if len(found) == 1 and not is_opposite:
            return _click(screen, snapshot.ref, found[0][0])
        listed = _listed(snapshot, more)
        count = "Nothing says exactly"
        if len(found) > 1:
            count = f"{len(found)} things match"
        return listed.model_copy(
            update={
                "ok": False,
                "message": f"{count} {params.name} in {snapshot.ref.title}. "
                "Nothing was clicked. Pick the right one from this list with click_control.",
            }
        )

    return ToolSpec(
        name="click",
        description=(
            "Click something by the words on it, in any window. The quickest way to click: it "
            "brings the window to the front and reads it by itself. If the words do not settle it, "
            "it returns the same list as read_screen."
        ),
        params=ClickParams,
        tier=RiskTier.SENSITIVE,
        handler=run,
        outside_text=True,
        irreversible=(
            "A click can send, buy, change or delete something. Jarvis cannot take it back."
        ),
    )


def _click_control_spec(screen: _Screen) -> ToolSpec[Any]:
    def run(params: Any) -> ActionResult:
        return _click(screen, params.snapshot, params.number)

    return ToolSpec(
        name="click_control",
        description=(
            "Click one control from the last read_screen. Refused if it has moved or changed "
            "since then."
        ),
        params=_control_params(screen),
        tier=RiskTier.SENSITIVE,
        handler=run,
        outside_text=True,
        irreversible=(
            "A click can send, buy, change or delete something. Jarvis cannot take it back."
        ),
    )


def _fill_control_spec(screen: _Screen) -> ToolSpec[Any]:
    base: Any = _control_params(screen)

    def require_typing_place(window: WindowInfo) -> None:
        if takes_commands(window):
            raise Refusal("text in dialogs and in File Explorer could start a program")

    def require_fillable(control: Control, text: str) -> None:
        if control.password:
            raise Refusal("password fields are off limits")
        if not control.editable:
            raise Refusal("that control is not a text field that can be changed")
        if "\n" in text and not (control.multiline and control.settable and not control.filled):
            raise Refusal("only an empty text field for several lines takes more than one line")

    class FillControlParams(base):  # type: ignore[misc]
        text: str = Field(
            min_length=1,
            max_length=500,
            description="The text. One line, unless the field takes several. Enter is never "
            "pressed.",
        )

        @field_validator("text")
        @classmethod
        def _require_fitting(cls, value: str, info: ValidationInfo) -> str:
            value = value.replace("\r\n", "\n")
            if not all(map(is_plain_line, value.split("\n"))):
                raise ValueError("must be plain text without control characters")
            if {"snapshot", "number"} <= info.data.keys():
                snapshot, control, _ = screen.control(info.data["snapshot"], info.data["number"])
                require_typing_place(_window_of(screen.backend, snapshot.window))
                require_fillable(control, value)
            return value

    def run(params: Any) -> ActionResult:
        window, control, label, _ = screen.aim(params.snapshot, params.number)
        require_typing_place(window)
        require_fillable(control, params.text)
        # A long text is added to, because replacing it could lose a whole document.
        if control.settable and not (control.multiline and control.filled):
            try:
                holds_it = screen.backend.set_control_text(control, params.text)
            except OSError:
                return ActionResult(
                    ok=False,
                    message=f"Windows did not confirm the text for {label} in {window.title}. "
                    "Look at the field before trying again.",
                )
            if holds_it:
                return ActionResult(ok=True, message=f"Filled in {label} in {window.title}.")
            return ActionResult(
                ok=False,
                message=f"Jarvis filled in {label} in {window.title}, but the field does not "
                "show exactly that text. Look at it before going on.",
            )
        if not screen.backend.focus_control(control):
            raise _stop("the field did not take the cursor")
        return screen.type_line(window, params.text)

    return ToolSpec(
        name="fill_control",
        description=(
            "Write text into one text field from the last read_screen. It replaces what the "
            "field holds, or adds to a long text at the cursor. Never presses Enter, and refuses "
            "password fields, terminals, dialogs, File Explorer and private windows."
        ),
        params=FillControlParams,
        tier=RiskTier.SENSITIVE,
        handler=run,
        outside_text=True,
        irreversible=(
            "Text that is already in the field can be replaced. Jarvis cannot bring it back."
        ),
        unlogged=frozenset({"text"}),
    )


def _front_params(screen: _Screen) -> type[ToolParams]:
    class FrontWindowParams(ToolParams):
        # Filled in here, not by the model, so that approval shows which window is meant.
        window: SkipJsonSchema[WindowRef]

        @model_validator(mode="before")
        @classmethod
        def _name_window(cls, value: Any) -> Any:
            if isinstance(value, dict) and "window" not in value:
                return value | {"window": _ref(screen.front(acting=True)).model_dump()}
            return value

        @field_validator("window")
        @classmethod
        def _require_usable(cls, value: WindowRef) -> WindowRef:
            screen.allow(_window_of(screen.backend, value), acting=True)
            return value

    return FrontWindowParams


def _scroll_window_spec(screen: _Screen) -> ToolSpec[Any]:
    base: Any = _front_params(screen)

    class ScrollWindowParams(base):  # type: ignore[misc]
        direction: Literal["up", "down"]
        amount: int = Field(
            default=5, ge=1, le=20, description="Steps of the mouse wheel. 5 is about half a page."
        )

    def run(params: Any) -> ActionResult:
        backend = screen.backend
        window = screen.take_window(params.window)
        # Where the pointer already is, because a window can have several parts that scroll.
        place = backend.pointer_position()
        if place is None or backend.window_at(*place) != window.id:
            place = backend.window_center(window.id)
        screen.require_clear(window, place)
        backend.scroll(*place, params.amount if params.direction == "up" else -params.amount)
        return ActionResult(
            ok=True, message=f"Turned the wheel {params.direction} in {window.title}."
        )

    return ToolSpec(
        name="scroll_window",
        description="Scroll the window in front up or down.",
        params=ScrollWindowParams,
        tier=RiskTier.LOW,
        handler=run,
        outside_text=True,
    )


def _shortcut_spec(
    screen: _Screen,
    name: str,
    description: str,
    choices: Any,
    press: Callable[[Any], None],
    tier: RiskTier,
    warning: str = "",
) -> ToolSpec[Any]:
    base: Any = _front_params(screen)

    class ShortcutParams(base):  # type: ignore[misc]
        name: choices

        @field_validator("name")
        @classmethod
        def _require_tabs(cls, value: Shortcut, info: ValidationInfo) -> Shortcut:
            window = info.data.get("window")
            if window and value in _ONLY_WITH_TABS and not _TABBED_APPS.fullmatch(window.app):
                raise ValueError("only works in a web browser or File Explorer")
            return value

    def run(params: Any) -> ActionResult:
        window = screen.take_window(params.window)
        field = screen.backend.focused_field()
        if field is None and not window.unlimited:
            raise _stop("Windows cannot tell what is selected")
        if field and field.password:
            raise _stop("a password field is selected")
        if field and field.terminal and not window.unlimited:
            raise _stop("a terminal is selected")
        if params.name in {"enter", "paste"} and takes_commands(window):
            raise _stop("this key could start a program there")
        screen.require_clear(window)
        press(params.name)
        spoken = params.name.replace("_", " ")
        return ActionResult(ok=True, message=f"Pressed the keys for {spoken} in {window.title}.")

    return ToolSpec(
        name=name,
        description=description,
        params=ShortcutParams,
        tier=tier,
        handler=run,
        outside_text=True,
        irreversible=warning,
    )


def screen_specs(
    backend: OSBackend,
    cancelled: Callable[[], bool],
    on_target: Callable[[Target], None] = lambda _: None,
    *,
    apps: AppList | None = None,
) -> list[ToolSpec[Any]]:
    """Return the screen tools. `on_target` is called just before an action on a control.

    `apps` is given only with full control, which adds the tools that nothing asks about.
    """
    screen = _Screen(backend, cancelled, on_target)
    specs = [
        _read_screen_spec(screen),
        _click_control_spec(screen),
        _fill_control_spec(screen),
        _scroll_window_spec(screen),
        _shortcut_spec(
            screen,
            "press_shortcut",
            "Press the keys for one harmless command in the window in front: "
            f"{', '.join(get_args(SafeShortcut))}.",
            SafeShortcut,
            backend.press_shortcut,
            RiskTier.LOW,
        ),
        _shortcut_spec(
            screen,
            "press_changing_shortcut",
            "Press the keys for one command that can change something in the window in front: "
            f"{', '.join(get_args(ChangingShortcut))}.",
            ChangingShortcut,
            backend.press_shortcut,
            RiskTier.SENSITIVE,
            "This can change a text, or lose what was typed into a web page.",
        ),
    ]
    if apps is not None:
        specs.append(_click_spec(screen, apps))
        specs.append(
            _shortcut_spec(
                screen,
                "press_key",
                f"Press one key in the window in front: {', '.join(get_args(PlainKey))}. "
                "Use enter to start a search after typing it.",
                PlainKey,
                backend.press_key,
                RiskTier.SENSITIVE,
                "Enter or Space can send or confirm something. Jarvis cannot take it back.",
            )
        )
    return specs
