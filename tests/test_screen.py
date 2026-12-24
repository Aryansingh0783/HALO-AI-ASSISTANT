"""The screen tools through the real registry, on a PC in memory."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from jarvis.actions import desktop, screen
from jarvis.actions.apps import AppList
from jarvis.actions.registry import ActionRegistry, ActionResult
from jarvis.actions.screen import Target, screen_specs
from jarvis.actions.uia import Control, FocusedField
from jarvis.actions.windows import WindowInfo
from jarvis.safety.audit import AuditLogger
from jarvis.safety.policy import SafetyPolicy
from tests.conftest import (
    BROWSER,
    INCOGNITO,
    NOTEPAD,
    TERMINAL,
    FakeApprover,
    FakeBackend,
    Rows,
)


def control(role: str, name: str, y: int, **more: Any) -> Control:
    return Control(handle=y, role=role, name=name, x=100, y=y, width=80, height=20, **more)


SAVE = control("button", "Save", 10)
DELETE = control("button", "Delete", 40)
DELETE_TOO = control("button", "Delete", 70)
SEARCH = control("text field", "Search", 100, editable=True, settable=True)
PAPER = control("text area", "Text editor", 130, editable=True, multiline=True, filled=True)
SECRET = control("password field", "Password", 160, password=True)
NUMBERS = {"Save": 1, "Delete": 2, "Search": 4, "Text editor": 5, "Password": 6}


class Desk:
    def __init__(self, backend: FakeBackend, audit_path: Path) -> None:
        self.backend = backend
        self.approver = FakeApprover()
        self.cancelled = False
        self.targets: list[Target] = []
        self.on_target: Callable[[], None] = lambda: None
        self.registry = ActionRegistry(
            screen_specs(backend, lambda: self.cancelled, self._mark),
            SafetyPolicy(),
            self.approver,
            AuditLogger(audit_path),
        )

    def _mark(self, target: Target) -> None:
        self.targets.append(target)
        self.on_target()

    def run(self, tool: str, **args: object) -> ActionResult:
        # Not from the model, so that only the tier decides whether it asks.
        return self.registry.execute(tool, args, transcript="said", from_model=False)

    def read(self) -> Any:
        result = self.run("read_screen")
        assert result.ok, result.message
        return result.data

    def use(self, tool: str, name: str, **args: object) -> ActionResult:
        snapshot = self.read()["snapshot"]
        return self.run(tool, snapshot=snapshot, number=NUMBERS[name], name=name, **args)

    def click(self, name: str = "Save") -> ActionResult:
        return self.use("click_control", name)

    def fill(self, name: str = "Search", text: str = "cats") -> ActionResult:
        return self.use("fill_control", name, text=text)

    def approve_then(self, change: Callable[[], None]) -> None:
        def answer(_: object) -> bool:
            change()
            return True

        self.approver.request = answer  # type: ignore[method-assign, assignment]


@pytest.fixture
def desk(backend: FakeBackend, audit_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    monkeypatch.setattr(screen, "_POLL_S", 0)
    monkeypatch.setattr(screen, "_KEY_GAP_S", 0)
    monkeypatch.setattr(screen, "_CHANGE_WAITS_S", (0, 0))
    monkeypatch.setattr(desktop, "_KEY_GAP_S", 0)
    monkeypatch.setattr(desktop, "_MOUSE_STILL_S", 0.3)
    monkeypatch.setattr(desktop, "_MOUSE_PAUSE_S", 0.1)
    for wait in ("_KEYS_RELEASED_S", "_UNCOVERED_S"):
        monkeypatch.setattr(screen, wait, 0.01)
    backend.foreground = NOTEPAD.id
    backend.controls = [SAVE, DELETE, DELETE_TOO, SEARCH, PAPER, SECRET]
    return Desk(backend, audit_path)


def test_read_lists_the_window_and_its_controls(desk: Desk, backend: FakeBackend) -> None:
    backend.controls = [SAVE, SEARCH.model_copy(update={"value": "dogs"})]
    backend.more_controls = True
    result = desk.run("read_screen")
    assert result.message == (
        "Found 2 controls in Untitled - Notepad. There are more, which were left out."
    )
    data: Any = result.data
    assert (data["app"], data["title"]) == ("notepad.exe", NOTEPAD.title)
    assert data["controls"] == [
        {"number": 1, "role": "button", "name": "Save"},
        {"number": 2, "role": "text field", "name": "Search", "value": "dogs"},
    ]
    assert backend.effects == [] and not desk.approver.requests


def test_control_names_and_values_stay_out_of_the_log(desk: Desk, audit_path: Path) -> None:
    desk.read()
    assert "Search" not in audit_path.read_text("ascii")


def test_the_same_screen_keeps_its_id(desk: Desk, backend: FakeBackend) -> None:
    first = desk.read()["snapshot"]
    assert desk.read()["snapshot"] == first
    backend.controls = [SAVE]
    assert desk.read()["snapshot"] != first


def test_a_refused_click_is_not_asked_about_again_after_a_second_look(desk: Desk) -> None:
    desk.approver.answer = False
    desk.registry.new_request()
    for _ in range(2):
        snapshot = desk.read()["snapshot"]
        args = {"snapshot": snapshot, "number": 1, "name": "Save"}
        assert not desk.registry.execute("click_control", args, transcript="t").ok
    assert len(desk.approver.requests) == 1


def test_behind_jarvis_is_the_window_that_counts(desk: Desk, backend: FakeBackend) -> None:
    backend.foreground, backend.behind_jarvis = 999, NOTEPAD.id
    assert desk.click().ok
    assert backend.effects == [("focus", NOTEPAD.id), ("press", "Save")]


FORBIDDEN = [
    (INCOGNITO, "off limits"),
    (BROWSER.model_copy(update={"accessible_name": None}), "off limits"),
    (WindowInfo(id=44, app="keepassxc.exe", title="Passwords"), "off limits"),
    (WindowInfo(id=44, app="credentialuibroker.exe", title="Sign in"), "sign-in"),
    (WindowInfo(id=44, app="a.exe", title="Windows Security"), "sign-in"),
    (
        WindowInfo(id=44, app="a.exe", title="x", window_class="Credential Dialog Xaml Host"),
        "sign-in",
    ),
]


@pytest.mark.parametrize(("window", "reason"), FORBIDDEN)
def test_private_windows_are_neither_read_nor_used(
    desk: Desk, backend: FakeBackend, window: WindowInfo, reason: str
) -> None:
    snapshot = desk.read()["snapshot"]
    backend.open_windows, backend.foreground, backend.reads = [window], window.id, 0
    calls: list[tuple[str, dict[str, object]]] = [
        ("read_screen", {}),
        ("scroll_window", {"direction": "down"}),
        ("press_shortcut", {"name": "find"}),
        ("press_changing_shortcut", {"name": "undo"}),
    ]
    for tool, args in calls:
        result = desk.run(tool, **args)
        assert not result.ok and reason in result.message
    assert not desk.run("click_control", snapshot=snapshot, number=1, name="Save").ok
    assert backend.reads == 0 and backend.effects == [] and not desk.approver.requests


def test_an_elevated_window_is_refused(desk: Desk, backend: FakeBackend) -> None:
    backend.elevated = {NOTEPAD.id}
    result = desk.run("read_screen")
    assert not result.ok and "administrator" in result.message and backend.reads == 0


def test_no_window_at_all(desk: Desk, backend: FakeBackend) -> None:
    backend.foreground = 999
    assert "no window is open" in desk.run("read_screen").message


def test_a_window_that_turns_private_while_it_is_read_is_refused(
    desk: Desk, backend: FakeBackend
) -> None:
    def navigate() -> None:
        backend.open_windows = [INCOGNITO.model_copy(update={"id": NOTEPAD.id})]

    backend.on_read = navigate
    result = desk.run("read_screen")
    assert not result.ok and result.data is None


def test_a_terminal_can_be_read_but_not_used(desk: Desk, backend: FakeBackend) -> None:
    backend.foreground = TERMINAL.id
    for result in (
        desk.click(),
        desk.fill(),
        desk.run("scroll_window", direction="up"),
        desk.run("press_shortcut", name="copy"),
    ):
        assert not result.ok and "terminal" in result.message
    assert backend.effects == [] and not desk.approver.requests


def test_click_presses_the_control_and_marks_it_first(desk: Desk, backend: FakeBackend) -> None:
    desk.on_target = lambda: backend.effects.append(("marked",))
    result = desk.click()
    assert result.ok
    assert result.message == "Clicked Save in Untitled - Notepad. Nothing visible changed."
    assert backend.effects == [("marked",), ("press", "Save")]
    assert desk.targets == [Target(x=100, y=10, width=80, height=20, label="Save")]


def test_approval_shows_the_window_and_the_control(desk: Desk) -> None:
    desk.click()
    (request,) = desk.approver.requests
    shown = json.loads(request.args_json)
    assert shown["snapshot"]["app"] == "notepad.exe"
    assert shown["snapshot"]["title"] == NOTEPAD.title
    assert shown["name"] == "Save" and "take it back" in request.irreversible


def test_one_of_several_equal_names_is_told_apart(desk: Desk) -> None:
    names = [row["name"] for row in desk.read()["controls"]]
    assert names[1:3] == ["Delete (1 of 2)", "Delete (2 of 2)"]
    assert desk.click("Delete").ok
    assert json.loads(desk.approver.requests[0].args_json)["name"] == "Delete (1 of 2)"


def test_without_a_pattern_there_is_one_real_click(desk: Desk, backend: FakeBackend) -> None:
    backend.can_press = False
    assert desk.click().ok and backend.effects == [("click", 140, 20)]


@pytest.mark.parametrize("can_press", [True, False])
def test_an_unclear_click_is_never_repeated(
    desk: Desk, backend: FakeBackend, can_press: bool
) -> None:
    def fail() -> None:
        raise OSError

    backend.can_press, backend.on_press = can_press, fail
    result = desk.click()
    assert not result.ok and "may still have worked" in result.message
    assert len(backend.effects) == 1


@pytest.mark.parametrize(
    ("number", "name", "reason"),
    [(1, "Delete", "called Save"), (99, "Save", "no control number"), (0, "Save", "greater than")],
)
def test_number_and_name_must_fit(desk: Desk, number: int, name: str, reason: str) -> None:
    snapshot = desk.read()["snapshot"]
    result = desk.run("click_control", snapshot=snapshot, number=number, name=name)
    assert not result.ok and reason in result.message and not desk.approver.requests


def test_an_old_or_invented_snapshot_is_refused(desk: Desk, backend: FakeBackend) -> None:
    args = {"number": 1, "name": "Save"}
    assert "read the screen again" in desk.run("click_control", snapshot="x", **args).message
    old = desk.read()["snapshot"]
    backend.controls = [SAVE]
    desk.read()
    assert "read the screen again" in desk.run("click_control", snapshot=old, **args).message
    forged = {"id": old, "app": "notepad.exe", "title": "Harmless"}
    assert not desk.run("click_control", snapshot=forged, **args).ok
    assert backend.effects == [] and not desk.approver.requests


def _change(**update: object) -> Callable[[Desk], None]:
    def change(desk: Desk) -> None:
        desk.backend.controls = [SAVE.model_copy(update=update)]

    return change


def _set(name: str, value: object) -> Callable[[Desk], None]:
    return lambda desk: setattr(desk.backend, name, value)


def _cancel(desk: Desk) -> None:
    desk.cancelled = True


IN_THE_WAY = [
    (_change(y=13), "moved or changed"),
    (_change(name="Delete all"), "moved or changed"),
    (_change(role="link"), "moved or changed"),
    (_set("controls", []), "moved or changed"),
    (_set("foreground", BROWSER.id), "another window came to the front"),
    (_set("covered_by", BROWSER.id), "another window covers"),
    (_set("input_held", True), "key or mouse button"),
    (_set("pointer_in_corner", True), "corner"),
    (_set("open_windows", [NOTEPAD.model_copy(update={"title": "b"})]), "changed or closed"),
    (_set("elevated", {NOTEPAD.id}), "administrator"),
    (_cancel, "cancelled"),
]


@pytest.mark.parametrize(("change", "reason"), IN_THE_WAY)
@pytest.mark.parametrize("tool", ["click", "fill"])
def test_whatever_changes_during_approval_stops_it(
    desk: Desk, backend: FakeBackend, change: Callable[[Desk], None], reason: str, tool: str
) -> None:
    desk.approve_then(lambda: change(desk))
    result = desk.click() if tool == "click" else desk.fill()
    assert not result.ok
    if tool == "click":
        assert reason in result.message
    assert backend.effects == []


@pytest.mark.parametrize(
    ("change", "reason"), [row for row in IN_THE_WAY if row[1] != "administrator"]
)
def test_whatever_changes_after_the_mark_stops_it(
    desk: Desk, backend: FakeBackend, change: Callable[[Desk], None], reason: str
) -> None:
    desk.on_target = lambda: change(desk)
    result = desk.click()
    assert not result.ok and reason in result.message and backend.effects == []


def test_a_moving_mouse_stops_it(
    desk: Desk, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    places = iter(range(10**9))
    monkeypatch.setattr(backend, "pointer_position", lambda: (next(places) * 9, 500))
    result = desk.click()
    assert not result.ok and "mouse kept moving" in result.message and backend.effects == []


def test_a_window_that_stays_behind_is_not_clicked(desk: Desk, backend: FakeBackend) -> None:
    backend.foreground, backend.behind_jarvis = 999, NOTEPAD.id
    backend.refuses_focus = True
    assert "did not come to the front" in desk.click().message
    assert backend.effects == [("focus", NOTEPAD.id)]


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (_change(state="on"), "Something in the window changed."),
        (_set("foreground", BROWSER.id), "News - Google Chrome is in front now."),
        (_set("open_windows", [BROWSER]), "That window is closed now."),
        (
            _set("open_windows", [NOTEPAD.model_copy(update={"title": "a.txt"})]),
            "The window is now called a.txt.",
        ),
        (_set("read_error", OSError()), "Jarvis could not check what changed."),
        (_cancel, "Jarvis did not check what changed."),
    ],
)
def test_the_result_says_what_changed(
    desk: Desk, backend: FakeBackend, change: Callable[[Desk], None], said: str
) -> None:
    backend.on_press = lambda: change(desk)
    result = desk.click()
    assert result.ok and result.message == f"Clicked Save in Untitled - Notepad. {said}"


def test_the_title_of_a_private_window_is_not_told(desk: Desk, backend: FakeBackend) -> None:
    def open_private() -> None:
        backend.open_windows.append(INCOGNITO)
        backend.foreground = INCOGNITO.id

    backend.on_press = open_private
    message = desk.click().message
    assert "Another window is in front now." in message and "Secret" not in message


def test_a_field_is_filled(desk: Desk, backend: FakeBackend, audit_path: Path) -> None:
    result = desk.fill(text="private words")
    assert result.message == "Filled in Search in Untitled - Notepad."
    assert backend.effects == [("fill", "Search", "private words")] and len(desk.targets) == 1
    assert "private words" in desk.approver.requests[0].args_json
    assert "private words" not in audit_path.read_text("ascii")


def test_a_field_that_shows_something_else_is_reported(desk: Desk, backend: FakeBackend) -> None:
    backend.field_takes_text = False
    result = desk.fill()
    assert not result.ok and "does not show exactly that text" in result.message


def test_a_document_is_added_to_by_typing(desk: Desk, backend: FakeBackend) -> None:
    for settable in (False, True):
        backend.controls[4] = PAPER.model_copy(update={"settable": settable})
        backend.typed = ""
        result = desk.fill("Text editor", "hi")
        assert result.ok and result.message == "Typed 2 characters into Untitled - Notepad."
        assert backend.typed == "hi"
        assert not any(effect[0] == "fill" for effect in backend.effects)


@pytest.mark.parametrize(
    "field",
    [
        None,
        FocusedField(editable=True, password=True),
        FocusedField(editable=False, password=False),
    ],
)
def test_typing_checks_where_the_cursor_is(
    desk: Desk, backend: FakeBackend, field: FocusedField | None
) -> None:
    backend.field = field
    assert not desk.fill("Text editor").ok and backend.typed == ""


@pytest.mark.parametrize(
    "change",
    [
        _set("foreground", BROWSER.id),
        _set("field", FocusedField(editable=True, password=True)),
        _set("field", None),
        _set("input_held", True),
        _set("pointer_in_corner", True),
        _cancel,
    ],
)
def test_typing_stops_at_the_next_character(
    desk: Desk, backend: FakeBackend, change: Callable[[Desk], None]
) -> None:
    def after_two() -> None:
        if len(backend.typed) == 2:
            change(desk)

    backend.on_type = after_two
    result = desk.fill("Text editor", "hello")
    assert result.message.startswith("Typed 2 of 5 characters") and backend.typed == "he"
    assert not result.ok


def test_typing_reports_what_windows_refused(desk: Desk, backend: FakeBackend) -> None:
    def refuse() -> None:
        raise OSError

    backend.on_type = refuse
    assert "Typed 0 of 5" in desk.fill("Text editor", "hello").message


def test_a_document_that_does_not_take_the_cursor(desk: Desk, backend: FakeBackend) -> None:
    backend.field_takes_text = False
    assert "did not take the cursor" in desk.fill("Text editor").message and backend.typed == ""


@pytest.mark.parametrize(
    ("name", "text", "reason"),
    [
        ("Password", "x", "password fields are off limits"),
        ("Save", "x", "not a text field"),
        ("Search", "a\nb", "more than one line"),
        ("Text editor", "a\nb", "more than one line"),
        ("Search", "a\tb", "plain text"),
        ("Search", "a\u202eb", "plain text"),
        ("Search", "", "at least 1"),
        ("Search", "x" * 501, "at most 500"),
    ],
)
def test_what_cannot_be_filled_in(
    desk: Desk, backend: FakeBackend, name: str, text: str, reason: str
) -> None:
    result = desk.fill(name, text)
    assert not result.ok and reason in result.message
    assert backend.effects == [] and not desk.approver.requests


def test_several_lines_go_into_an_empty_field_at_once(desk: Desk, backend: FakeBackend) -> None:
    backend.controls[4] = PAPER.model_copy(update={"settable": True, "filled": False})
    assert desk.fill("Text editor", "a\r\nb").ok
    assert backend.effects == [("fill", "Text editor", "a\nb")] and backend.typed == ""


def test_scrolling_stays_where_the_pointer_is(desk: Desk, backend: FakeBackend) -> None:
    assert desk.run("scroll_window", direction="down").ok
    backend.pointer = None
    assert desk.run("scroll_window", direction="up", amount=2).ok
    assert backend.effects == [("scroll", 500, 500, -5), ("scroll", 640, 360, 2)]


@pytest.mark.parametrize("amount", [0, 21, -1])
def test_scrolling_is_limited(desk: Desk, backend: FakeBackend, amount: int) -> None:
    assert not desk.run("scroll_window", direction="up", amount=amount).ok
    assert backend.effects == []


def test_a_covered_window_is_not_scrolled(desk: Desk, backend: FakeBackend) -> None:
    backend.covered_by = BROWSER.id
    assert "covers" in desk.run("scroll_window", direction="up").message
    assert backend.effects == []


def test_approval_names_the_window_that_will_scroll(desk: Desk) -> None:
    desk.registry.saw_outside_text()
    for tool, args in (("scroll_window", {"direction": "up"}), ("press_shortcut", {"name": "end"})):
        assert desk.registry.execute(tool, args, transcript="t").ok
        shown = json.loads(desk.approver.requests[-1].args_json)
        assert shown["window"] == {"id": NOTEPAD.id, "app": "notepad.exe", "title": NOTEPAD.title}


def test_the_model_is_not_told_about_the_window_argument(desk: Desk) -> None:
    schemas = {s.name: s.input_schema for s in desk.registry.schemas()}
    for schema in schemas.values():
        assert "window" not in schema["properties"] and "window" not in schema.get("required", [])
        assert "$ref" not in json.dumps(schema["properties"])
        assert all(
            field["type"] in {"string", "integer"} for field in schema["properties"].values()
        )
    assert not desk.run("scroll_window", direction="up", window="chrome").ok


@pytest.mark.parametrize(
    ("tool", "name"),
    [("press_shortcut", "copy"), ("press_changing_shortcut", "undo")],
)
def test_shortcuts(
    desk: Desk, backend: FakeBackend, audit_rows: Rows, tool: str, name: str
) -> None:
    result = desk.run(tool, name=name)
    assert result.message == f"Pressed the keys for {name} in Untitled - Notepad."
    assert backend.effects == [("shortcut", name)]
    assert len(desk.approver.requests) == (name == "undo")
    assert [row["event"] for row in audit_rows()] == ["intent", "ok"]


@pytest.mark.parametrize("name", ["enter", "delete", "close", "paste", "alt+f4", "undo", "refresh"])
def test_no_other_keys_without_asking(desk: Desk, backend: FakeBackend, name: str) -> None:
    assert not desk.run("press_shortcut", name=name).ok and backend.effects == []


def test_browser_keys_are_only_for_browsers(desk: Desk, backend: FakeBackend) -> None:
    calls = [("press_shortcut", "back"), ("press_changing_shortcut", "refresh")]
    for tool, name in calls:
        assert "web browser" in desk.run(tool, name=name).message
    assert backend.effects == [] and not desk.approver.requests
    backend.foreground = BROWSER.id
    assert all(desk.run(tool, name=name).ok for tool, name in calls)


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        (None, "cannot tell"),
        (FocusedField(editable=True, password=True), "password"),
        (FocusedField(editable=False, password=False, terminal=True), "terminal"),
    ],
)
def test_no_shortcut_into_a_password_field_or_terminal(
    desk: Desk, backend: FakeBackend, field: FocusedField | None, reason: str
) -> None:
    backend.field = field
    result = desk.run("press_shortcut", name="copy")
    assert not result.ok and reason in result.message and backend.effects == []


RUN = WindowInfo(id=44, app="explorer.exe", title="Run", window_class="#32770")
FOLDER = WindowInfo(id=44, app="explorer.exe", title="Docs", window_class="CabinetWClass")
SAVE_AS = WindowInfo(id=44, app="notepad.exe", title="Save as", window_class="#32770")
START = WindowInfo(id=44, app="searchhost.exe", title="Search")
POWERTOYS = WindowInfo(id=44, app="powertoys.powerlauncher.exe", title="PowerToys Run")


@pytest.mark.parametrize("window", [RUN, FOLDER, SAVE_AS, START, POWERTOYS])
def test_no_text_goes_where_it_could_start_a_program(
    desk: Desk, backend: FakeBackend, window: WindowInfo
) -> None:
    backend.open_windows, backend.foreground = [window], window.id
    assert not desk.fill(text="powershell -enc AAAA").ok
    assert backend.effects == [] and not desk.approver.requests


@pytest.mark.parametrize(
    ("window", "works"),
    [(RUN, False), (START, False), (POWERTOYS, False), (FOLDER, True), (SAVE_AS, True)],
)
def test_run_and_start_cannot_be_clicked(
    desk: Desk, backend: FakeBackend, window: WindowInfo, works: bool
) -> None:
    backend.open_windows, backend.foreground = [window], window.id
    assert desk.click().ok is works
    assert len(desk.approver.requests) == works


def test_a_check_box_that_changed_during_approval_is_left_alone(
    desk: Desk, backend: FakeBackend
) -> None:
    box = control("check box", "Save", 10, state="off")
    backend.controls = [box]
    assert desk.click().ok
    assert json.loads(desk.approver.requests[0].args_json)["name"] == "Save, now off"
    backend.effects.clear()
    desk.approve_then(
        lambda: setattr(backend, "controls", [box.model_copy(update={"state": "on"})])
    )
    assert not desk.click().ok and backend.effects == []


def test_a_click_reads_the_window_only_once(desk: Desk, backend: FakeBackend) -> None:
    backend.quick_look, backend.changed = True, True
    assert desk.click().message.endswith("Something in the window changed.")
    assert backend.reads == 1 and ("press", "Save") in backend.effects


def test_a_quick_look_that_shows_something_else_stops_the_click(
    desk: Desk, backend: FakeBackend
) -> None:
    backend.quick_look = True
    snapshot = desk.read()["snapshot"]
    backend.controls = [SAVE.model_copy(update={"name": "Delete all"})]
    result = desk.run("click_control", snapshot=snapshot, number=1, name="Save")
    assert "moved or changed" in result.message and backend.effects == []


@pytest.fixture
def full(desk: Desk, backend: FakeBackend, audit_path: Path) -> Desk:
    desk.registry = ActionRegistry(
        screen_specs(backend, lambda: False, apps=AppList(backend, {})),
        SafetyPolicy(full_control=True),
        desk.approver,
        AuditLogger(audit_path),
    )
    return desk


@pytest.mark.parametrize(
    ("name", "window", "clicked"),
    [
        ("save", None, "Save"),
        ("Save", "notepad", "Save"),
        ("Save", "", "Save"),
        ("downloads", "front", "g Manage Downloads"),
    ],
)
def test_something_is_clicked_by_its_name_in_one_step(
    full: Desk, backend: FakeBackend, name: str, window: str | None, clicked: str
) -> None:
    backend.texts = [control("text", "g Manage Downloads", 300)]
    result = full.run("click", name=name, window=window)
    assert result.ok and result.message.startswith(f"Clicked {clicked} in ")
    assert full.approver.requests == []


@pytest.mark.parametrize(
    ("name", "said"), [("Delete", "2 things match"), ("Print", "Nothing says")]
)
def test_an_unclear_name_clicks_nothing_and_returns_the_list(
    full: Desk, backend: FakeBackend, name: str, said: str
) -> None:
    result = full.run("click", name=name)
    assert not result.ok and result.message.startswith(said) and backend.effects == []
    data: Any = result.data
    picked = full.run("click_control", snapshot=data["snapshot"], number=1, name="Save")
    assert picked.ok


def test_a_change_too_small_for_the_picture_is_found_by_reading(
    desk: Desk, backend: FakeBackend
) -> None:
    backend.quick_look, backend.changed = True, False
    backend.on_press = lambda: setattr(
        backend, "controls", [SAVE.model_copy(update={"state": "on"})]
    )
    assert "Something in the window changed." in desk.click().message


@pytest.mark.parametrize(
    ("names", "wanted"),
    [(("Yes", "Don't save", "Cancel"), "save"), (("Delete", "Delete"), "delete")],
)
def test_the_opposite_or_one_of_several_is_not_clicked(
    full: Desk, backend: FakeBackend, names: tuple[str, ...], wanted: str
) -> None:
    backend.controls = [control("button", name, 100 + 40 * i) for i, name in enumerate(names)]
    backend.texts = [control("text", "Delete", 400)] if wanted == "delete" else []
    result = full.run("click", name=wanted)
    assert not result.ok and result.data and backend.effects == []
