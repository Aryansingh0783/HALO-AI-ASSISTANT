import time
from collections.abc import Callable
from itertools import count
from pathlib import Path
from typing import Any

import pytest

from jarvis.actions import desktop
from jarvis.actions.apps import AppList
from jarvis.actions.desktop import (
    close_app_spec,
    focus_window_spec,
    list_windows_spec,
    minimize_window_spec,
    take_screenshot_spec,
    type_text_spec,
)
from jarvis.actions.registry import ActionRegistry, ActionResult, ToolSpec
from jarvis.actions.uia import FocusedField
from jarvis.actions.windows import WindowInfo
from jarvis.safety.audit import AuditLogger
from jarvis.safety.policy import Decision, SafetyPolicy
from tests.conftest import (
    BROWSER,
    INCOGNITO,
    NOTEPAD,
    TERMINAL,
    FakeApprover,
    FakeBackend,
    Rows,
)

APPS = {"notepad": r"C:\Windows\System32\notepad.exe", "vs code": r"C:\x\Code.exe"}
CODE = WindowInfo(id=55, app="code.exe", title="main.py")
KEEPASS = WindowInfo(id=66, app="keepassxc.exe", title="Passwords")


class Runner:
    def __init__(self, backend: FakeBackend, audit_path: Path) -> None:
        self.backend = backend
        self.approver = FakeApprover()
        self.audit = AuditLogger(audit_path)
        self.cancelled: Callable[[], bool] = lambda: False

    def run(self, spec: ToolSpec[Any], args: dict[str, object]) -> ActionResult:
        registry = ActionRegistry([spec], SafetyPolicy(), self.approver, self.audit)
        return registry.execute(spec.name, args, transcript="said")

    def type(self, text: str = "hello", window: object = "notepad") -> ActionResult:
        spec = type_text_spec(self.backend, AppList(self.backend, APPS), lambda: self.cancelled())
        return self.run(spec, {"window": window, "text": text})


@pytest.fixture
def runner(backend: FakeBackend, audit_path: Path, monkeypatch: pytest.MonkeyPatch) -> Runner:
    monkeypatch.setattr(desktop, "_KEY_GAP_S", 0)
    for wait in ("_KEYS_RELEASED_S", "_FIELD_READY_S", "_CLOSE_S"):
        monkeypatch.setattr(desktop, wait, 0.01)
    return Runner(backend, audit_path)


def test_list_leaves_out_private_windows(runner: Runner, backend: FakeBackend) -> None:
    backend.open_windows = [NOTEPAD, INCOGNITO, KEEPASS]
    result = runner.run(list_windows_spec(backend), {})
    assert result.data == [{"id": 11, "app": "notepad.exe", "title": "Untitled - Notepad"}]
    assert result.message == "1 window is open. Private windows and password managers are left out."


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ("notepad", NOTEPAD),
        ("NotePad.exe", NOTEPAD),
        ("11", NOTEPAD),
        (11, NOTEPAD),
        ("vs  Code", CODE),
        ("news", BROWSER),
        ("chrome", BROWSER),
        (NOTEPAD.model_dump(include={"id", "app", "title"}), NOTEPAD),
    ],
)
def test_a_window_is_found_by_id_app_or_title(
    runner: Runner, backend: FakeBackend, query: object, found: WindowInfo
) -> None:
    # The browser title must not make "notepad" ambiguous.
    tutorial = BROWSER.model_copy(update={"id": 23, "title": "Notepad tips", "app": "edge.exe"})
    backend.open_windows += [CODE, tutorial]
    assert runner.run(focus_window_spec(backend, AppList(backend, APPS)), {"window": query}).ok
    assert backend.effects == [("focus", found.id)]


def test_hidden_characters_in_a_title_do_not_hide_the_window(
    runner: Runner, backend: FakeBackend
) -> None:
    edge = WindowInfo(id=77, app="msedge.exe", title="News - Microsoft\u200b Edge")
    backend.open_windows.append(edge)
    assert runner.run(
        focus_window_spec(backend, AppList(backend, APPS)), {"window": "microsoft edge"}
    ).ok
    assert backend.effects == [("focus", 77)]


@pytest.mark.parametrize(
    ("query", "reason"),
    [
        ("calculator", "no open window"),
        ("", "no open window"),
        ("secret plans", "off limits"),
        ("44", "off limits"),
        ("keepassxc", "off limits"),
        ("notepad", "2 windows match, so pass an id: 11 is Untitled - Notepad; 12 is b"),
        (None, "must be a window id or name"),
        (True, "no open window"),
        ({"id": 11, "app": "notepad.exe", "title": "Another title"}, "changed or closed"),
        ({"id": 44, "app": "chrome.exe", "title": INCOGNITO.title}, "changed or closed"),
        ({"id": 11}, "Field required"),
    ],
)
def test_an_unclear_or_private_window_is_refused(
    runner: Runner, backend: FakeBackend, query: object, reason: str
) -> None:
    backend.open_windows += [
        INCOGNITO,
        KEEPASS,
        NOTEPAD.model_copy(update={"id": 12, "title": "b"}),
    ]
    for spec in (
        focus_window_spec(backend, AppList(backend, APPS)),
        minimize_window_spec(backend, AppList(backend, APPS)),
    ):
        result = runner.run(spec, {"window": query})
        assert not result.ok and reason in result.message
    assert backend.effects == []


@pytest.mark.parametrize(
    "title",
    ["x - [InPrivate] - Microsoft Edge", "x — Mozilla Firefox Private Browsing", "x (Private)"],
)
def test_private_titles_are_recognised(runner: Runner, backend: FakeBackend, title: str) -> None:
    backend.open_windows = [WindowInfo(id=1, app="b.exe", title=title)]
    assert runner.run(list_windows_spec(backend), {}).data == []


def test_focus_failure_is_reported(runner: Runner, backend: FakeBackend) -> None:
    backend.refuses_focus = True
    assert not runner.run(
        focus_window_spec(backend, AppList(backend, APPS)), {"window": "notepad"}
    ).ok


def test_close_asks_the_window_and_checks_that_it_went(
    runner: Runner, backend: FakeBackend
) -> None:
    result = runner.run(close_app_spec(backend, AppList(backend, APPS)), {"window": "notepad"})
    assert result.ok and backend.effects == [("close", NOTEPAD.id)]


def test_close_says_when_the_window_stays(runner: Runner, backend: FakeBackend) -> None:
    backend.refuses_to_close = True
    result = runner.run(close_app_spec(backend, AppList(backend, APPS)), {"window": "notepad"})
    assert not result.ok and "still open" in result.message
    assert backend.effects == [("close", NOTEPAD.id)]


def test_close_is_limited_to_allowed_apps(runner: Runner, backend: FakeBackend) -> None:
    assert not runner.run(close_app_spec(backend, AppList(backend, APPS)), {"window": "chrome"}).ok
    assert backend.effects == [] and not runner.approver.requests


@pytest.mark.parametrize("change", [{"title": "Another document"}, {"id": 12}])
@pytest.mark.parametrize("make", [focus_window_spec, minimize_window_spec, close_app_spec])
def test_a_window_that_changes_during_approval_is_left_alone(
    runner: Runner,
    backend: FakeBackend,
    monkeypatch: pytest.MonkeyPatch,
    make: Any,
    change: dict[str, object],
) -> None:
    def swap(_: object) -> bool:
        backend.open_windows = [NOTEPAD.model_copy(update=change)]
        return True

    monkeypatch.setattr(runner.approver, "request", swap)
    for spec in (
        make(backend, AppList(backend, APPS)),
        type_text_spec(backend, AppList(backend, APPS), lambda: False),
    ):
        backend.open_windows = [NOTEPAD]
        args = {"window": "notepad"} | ({"text": "hi"} if spec.name == "type_text" else {})
        policy = SafetyPolicy({spec.name: Decision.ASK})
        registry = ActionRegistry([spec], policy, runner.approver, runner.audit)
        result = registry.execute(spec.name, args, transcript="said")
        assert not result.ok and result.message == "that window has changed or closed"
    assert backend.effects == []


@pytest.mark.parametrize(
    "app",
    ["1password", "bitwarden", "dashlane", "enpass", "keepass", "keepassxc", "lastpass"]
    + ["nordpass", "protonpass", "proton pass"],
)
def test_password_managers_are_off_limits(app: str) -> None:
    assert desktop.is_off_limits(WindowInfo(id=1, app=f"{app}.exe", title="x"))


@pytest.mark.parametrize(
    "app",
    ["windowsterminal", "windowsterminalpreview", "conhost", "openconsole", "cmd", "powershell"]
    + ["powershell_ise", "pwsh", "wsl", "bash", "mintty", "putty", "alacritty", "wezterm-gui"]
    + ["kitty", "hyper", "tabby", "regedit"],
)
def test_every_terminal_is_recognised_by_name(
    runner: Runner, backend: FakeBackend, app: str
) -> None:
    backend.open_windows = [WindowInfo(id=77, app=f"{app}.exe", title="x")]
    result = runner.type(window="77")
    assert "typing into a terminal" in result.message and backend.effects == []


def test_typing_focuses_the_window_first(runner: Runner, backend: FakeBackend) -> None:
    result = runner.type("héllo\u00a0👋")
    assert result.message == "Typed 7 characters into Untitled - Notepad."
    assert backend.effects[0] == ("focus", NOTEPAD.id) and backend.typed == "héllo\u00a0👋"


@pytest.mark.parametrize(
    "text", ["", "a\nb", "a\r", "a\tb", "a\x1b", "a\u2028b", "a\u202eb", "x" * 501]
)
def test_only_one_plain_line_can_be_typed(runner: Runner, backend: FakeBackend, text: str) -> None:
    assert not runner.type(text).ok
    assert backend.effects == [] and not runner.approver.requests


@pytest.mark.parametrize(
    "terminal",
    [
        TERMINAL,
        WindowInfo(id=33, app="python.exe", title="x", window_class="ConsoleWindowClass"),
        WindowInfo(id=33, app="", title="x", window_class="CASCADIA_HOSTING_WINDOW_CLASS"),
    ],
)
def test_terminals_are_never_typed_into(
    runner: Runner, backend: FakeBackend, terminal: WindowInfo
) -> None:
    backend.open_windows = [terminal]
    result = runner.type(window=terminal.id)
    assert "terminal is not allowed" in result.message
    assert backend.effects == [] and not runner.approver.requests


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        (FocusedField(editable=True, password=True), "a password field is selected"),
        (FocusedField(editable=False, password=True), "a password field is selected"),
        (FocusedField(editable=False, password=False), "no text field is selected"),
        (None, "no text field is selected"),
    ],
)
def test_only_an_ordinary_text_field_is_typed_into(
    runner: Runner, backend: FakeBackend, field: FocusedField | None, reason: str
) -> None:
    backend.field = field
    result = runner.type()
    assert not result.ok and reason in result.message and backend.typed == ""


def _lose_focus(runner: Runner) -> None:
    runner.backend.foreground = BROWSER.id


def _enter_password_field(runner: Runner) -> None:
    runner.backend.field = FocusedField(editable=True, password=True)


def _press_key(runner: Runner) -> None:
    runner.backend.input_held = True


def _move_to_corner(runner: Runner) -> None:
    runner.backend.pointer_in_corner = True


def _cancel(runner: Runner) -> None:
    runner.cancelled = lambda: True


@pytest.mark.parametrize(
    "interrupt", [_lose_focus, _enter_password_field, _press_key, _move_to_corner, _cancel]
)
def test_typing_stops_at_the_next_character(
    runner: Runner, backend: FakeBackend, audit_rows: Rows, interrupt: Callable[[Runner], None]
) -> None:
    def after_two() -> None:
        if len(backend.typed) == 2:
            interrupt(runner)

    backend.on_type = after_two
    result = runner.type()
    assert not result.ok and result.message.startswith("Typed 2 of 5 characters")
    assert backend.typed == "he"
    assert [row["event"] for row in audit_rows()] == ["intent", "failed"]


def test_typing_waits_for_the_approval_key_to_be_released(
    runner: Runner, backend: FakeBackend
) -> None:
    backend.input_held = True
    assert "key was held" in runner.type().message
    assert backend.effects == []


def test_typing_stops_if_the_window_does_not_come_to_the_front(
    runner: Runner, backend: FakeBackend
) -> None:
    backend.refuses_focus = True
    assert not runner.type().ok and backend.typed == ""


@pytest.fixture
def quick_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop, "_MOUSE_STILL_S", 0.02)
    monkeypatch.setattr(desktop, "_MOUSE_PAUSE_S", 0.1)


@pytest.mark.usefixtures("quick_pause")
@pytest.mark.parametrize(("move", "pauses"), [((506, 500), False), ((507, 500), True)])
def test_typing_pauses_while_the_mouse_moves(
    runner: Runner, backend: FakeBackend, move: tuple[int, int], pauses: bool
) -> None:
    times: list[float] = []

    def after_two() -> None:
        times.append(time.monotonic())
        if len(backend.typed) == 2:
            backend.pointer = move

    backend.on_type = after_two
    assert runner.type().ok and backend.typed == "hello"
    assert (times[2] - times[1] >= 0.02) is pauses


@pytest.mark.usefixtures("quick_pause")
def test_slow_mouse_movement_adds_up(
    runner: Runner, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mouse creeps 2 px per character, then keeps moving."""
    x = iter(count(500, 2))
    monkeypatch.setattr(backend, "pointer_position", lambda: (next(x), 500))
    result = runner.type("a longer text")
    assert not result.ok and "the mouse kept moving" in result.message
    assert 0 < len(backend.typed) < 6


@pytest.mark.usefixtures("quick_pause")
@pytest.mark.parametrize("interrupt", [_press_key, _move_to_corner, _cancel, _lose_focus])
def test_typing_does_not_resume_after_an_interruption_during_the_pause(
    runner: Runner,
    backend: FakeBackend,
    monkeypatch: pytest.MonkeyPatch,
    interrupt: Callable[[Runner], None],
) -> None:
    def after_two() -> None:
        if len(backend.typed) == 2:
            backend.pointer = (900, 500)
            monkeypatch.setattr(time, "sleep", lambda _: interrupt(runner))

    backend.on_type = after_two
    assert not runner.type().ok and backend.typed == "he"


def test_screenshots_stay_on_this_pc(runner: Runner, backend: FakeBackend) -> None:
    result = runner.run(take_screenshot_spec(backend, Path("C:/shots")), {})
    path = Path("C:/shots/2026-12-23 14-05-00-000000.png")
    assert backend.effects == [("screenshot", path)]
    assert result == ActionResult(ok=True, message=f"Saved a screenshot as {path}")


def test_a_key_tapped_while_the_window_comes_forward_stops_typing(
    runner: Runner, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows reports a finished key press only once. The first answer is for the approval prompt.
    answers = iter([False, True])
    monkeypatch.setattr(backend, "is_input_active", lambda: next(answers, False))
    assert "a key or mouse button was pressed" in runner.type().message
    assert backend.typed == ""


def test_typed_text_is_shown_for_approval_but_not_logged(runner: Runner, audit_path: Path) -> None:
    assert runner.type("private words").ok
    assert "private words" in runner.approver.requests[0].args_json
    log = audit_path.read_text("ascii")
    assert "private words" not in log and log.count("[13 characters]") == 2


def test_a_slow_field_check_cannot_hide_a_change(
    runner: Runner, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow() -> FocusedField | None:
        if backend.typed:
            backend.foreground = TERMINAL.id
        return backend.field

    monkeypatch.setattr(backend, "focused_field", slow)
    assert not runner.type().ok and backend.typed == "h"


def test_typing_reports_what_got_through_before_windows_refused(
    runner: Runner, backend: FakeBackend
) -> None:
    def refuse() -> None:
        backend.typed = backend.typed[:3]
        if len(backend.effects) > 4:
            raise OSError

    backend.on_type = refuse
    assert runner.type("abcdef").message.startswith("Typed 3 of 6 characters")


def test_a_browser_window_that_cannot_be_checked_is_private(
    runner: Runner, backend: FakeBackend
) -> None:
    backend.open_windows = [BROWSER.model_copy(update={"accessible_name": None})]
    assert runner.run(list_windows_spec(backend), {}).data == []
    assert not runner.run(take_screenshot_spec(backend, Path("C:/shots")), {}).ok
    assert backend.effects == []


@pytest.mark.parametrize("minimized", [True, False])
def test_no_screenshot_while_a_private_window_shows(
    runner: Runner, backend: FakeBackend, minimized: bool
) -> None:
    backend.open_windows.append(INCOGNITO.model_copy(update={"minimized": minimized}))
    assert runner.run(take_screenshot_spec(backend, Path("C:/shots")), {}).ok is minimized
    assert bool(backend.effects) is minimized


@pytest.mark.parametrize(
    "window",
    [
        WindowInfo(id=33, app="explorer.exe", title="Run", window_class="#32770"),
        WindowInfo(id=33, app="notepad.exe", title="Open", window_class="#32770"),
        WindowInfo(id=33, app="startmenuexperiencehost.exe", title="Start"),
        WindowInfo(id=33, app="taskmgr.exe", title="Task Manager"),
    ],
)
def test_nothing_is_typed_where_it_could_start_a_program(
    runner: Runner, backend: FakeBackend, window: WindowInfo
) -> None:
    backend.open_windows = [window]
    assert "start a program" in runner.type(window=window.id).message
    assert backend.effects == [] and not runner.approver.requests
