"""Reading the controls of a window, against a stand-in for UI Automation."""

import threading
from _ctypes import COMError
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import comtypes.client
import numpy as np
import pytest

from jarvis.actions import ocr, uia, win32, windows
from jarvis.actions.ocr import Text, join_words, turn_back
from jarvis.actions.uia import TEXT, Control, ScreenReader

BUTTON, EDIT, DOCUMENT, CHECK_BOX, TAB = 50000, 50004, 50030, 50002, 50019


def rect(left: int, top: int, width: int, height: int) -> SimpleNamespace:
    return SimpleNamespace(left=left, top=top, right=left + width, bottom=top + height)


class FakeElement:
    def __init__(
        self,
        kind: int,
        name: str | None = "",
        box: tuple[int, int, int, int] | None = None,
        **properties: Any,
    ) -> None:
        self.box = box
        self.value: str = properties.pop("text", "")
        self.password = properties.pop("password", False)
        self.live_reads: list[int] = []
        self.done: list[object] = []
        self.properties = {30003: kind, 30005: name, 30012: "", 30019: self.password}
        names = {"invoke": 30031, "toggle": 30041, "select": 30036, "has_value": 30043}
        names |= {"read_only": 30046, "has_text": 30040, "aria": 30102, "selected": 30079}
        names |= {"toggled": 30086, "class_name": 30012}
        self.properties |= {names[key]: value for key, value in properties.items()}

    @property
    def CachedBoundingRectangle(self) -> SimpleNamespace:  # noqa: N802
        assert self.box
        return rect(*self.box)

    def GetCachedPropertyValue(self, number: int) -> Any:  # noqa: N802
        assert number != 30045, "the text of every field would be fetched"
        return self.properties.get(number, False)

    def BuildUpdatedCache(self, _: object) -> "FakeElement":  # noqa: N802
        return self

    def GetCurrentPropertyValue(self, number: int) -> Any:  # noqa: N802
        if number in (30010, 30022):
            return number == 30010
        self.live_reads.append(number)
        return self.value

    def GetCurrentPattern(self, number: int) -> Any:  # noqa: N802
        def act(*args: object) -> None:
            self.done.append((number, *args))
            if number == 10002:
                self.value = str(args[0])

        pattern = SimpleNamespace(Invoke=act, Toggle=act, Select=act, SetValue=act)
        return SimpleNamespace(QueryInterface=lambda _: pattern)

    def SetFocus(self) -> None:  # noqa: N802
        self.done.append("focus")


class FakeClient:
    def __init__(self) -> None:
        self.elements: list[FakeElement] = []
        self.class_name = "Notepad"
        self.on_find: Callable[[], None] = lambda: None
        self.finds = 0
        self.picture = np.zeros((800, 1000), np.uint8)
        self.focused: object = None
        self.CurrentBoundingRectangle = rect(-100, 0, 1100, 800)

    @property
    def CurrentClassName(self) -> str:  # noqa: N802
        return self.class_name

    def ElementFromHandle(self, window: int) -> "FakeClient":  # noqa: N802
        return self

    def CreateCacheRequest(self) -> Any:  # noqa: N802
        return SimpleNamespace(AddProperty=lambda _: None)

    def CreatePropertyCondition(self, number: int, value: object) -> object:  # noqa: N802
        return (number, value)

    def CreateAndCondition(self, a: object, b: object) -> object:  # noqa: N802
        return ("and", a, b)

    def CreateOrCondition(self, a: object, b: object) -> object:  # noqa: N802
        return ("or", a, b)

    def FindAllBuildCache(self, scope: int, condition: object, request: object) -> Any:  # noqa: N802
        assert scope == 4 and (30010, True) in str_free(condition)
        self.finds += 1
        self.on_find()
        found = list(self.elements)
        for index, element in enumerate(found):
            element.box = element.box or (0, 30 * (index % 25), 100 + index, 20)
        return SimpleNamespace(Length=len(found), GetElement=found.__getitem__)

    def GetFocusedElement(self) -> object:  # noqa: N802
        return self.focused

    def CompareElements(self, a: object, b: object) -> bool:  # noqa: N802
        return a is b


def str_free(condition: Any) -> list[object]:
    """Flatten a condition into its parts."""
    if condition[0] in ("and", "or"):
        return str_free(condition[1]) + str_free(condition[2])
    return [condition]


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> FakeClient:
    fake = FakeClient()
    monkeypatch.setattr(uia, "_connect", lambda: fake)
    monkeypatch.setattr(win32, "use_physical_pixels", lambda: None)
    monkeypatch.setattr(win32, "window_title", lambda _: "")
    monkeypatch.setattr(uia, "_SHOWN_S", 0.05)
    monkeypatch.setattr(win32, "window_picture", lambda _: (0, 0, fake.picture))

    class AnyInterface:
        def __getattr__(self, name: str) -> str:
            return name

    monkeypatch.setattr(comtypes.client, "GetModule", lambda _: AnyInterface())
    return fake


def read(client: FakeClient, *elements: FakeElement) -> list[Control]:
    client.elements = list(elements)
    return ScreenReader().read(1).controls


def test_controls_are_described(client: FakeClient) -> None:
    button, box, tab, field = read(
        client,
        FakeElement(BUTTON, " Save\r\n as ", (-90, 10, 80, 20)),
        FakeElement(CHECK_BOX, "Wrap", toggle=True, toggled=1),
        FakeElement(TAB, "News", select=True, selected=True),
        FakeElement(EDIT, "Search", has_value=True, text="cats"),
    )
    assert (button.role, button.name, button.center) == ("button", "Save as", (-50, 20))
    assert (box.state, tab.state) == ("on", "selected")
    assert (field.value, field.editable, field.settable, field.filled) == ("cats", True, True, True)
    assert not button.editable and not field.multiline


def test_a_password_field_gives_nothing_away(client: FakeClient) -> None:
    for flag in (True, None):
        element = FakeElement(EDIT, "hunter2", has_value=True, text="hunter2", password=flag)
        (control,) = read(client, element)
        assert control.password and not control.editable and not control.settable
        assert "hunter2" not in control.model_dump_json()
        assert element.live_reads == []


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Card number", "4111"),
        ("API key", "abc"),
        ("PIN", "1234"),
        ("Notes", "4111 1111 1111 1111"),
        ("Notes", "password: hunter2"),
    ],
)
def test_private_looking_text_is_hidden(client: FakeClient, name: str, text: str) -> None:
    (control,) = read(client, FakeElement(EDIT, name, has_value=True, text=text))
    assert text not in control.model_dump_json() and "hidden" in control.value
    assert control.filled


def test_a_secret_in_a_name_is_hidden(client: FakeClient) -> None:
    (control,) = read(client, FakeElement(BUTTON, "Copy password: hunter2"))
    assert "hunter2" not in control.model_dump_json()


def test_what_cannot_be_used_is_left_out(client: FakeClient) -> None:
    assert (
        read(
            client,
            FakeElement(BUTTON, ""),
            FakeElement(BUTTON, "tiny", (5, 5, 3, 20)),
            FakeElement(BUTTON, "outside", (2000, 5, 50, 20)),
            FakeElement(99, "unknown kind"),
            FakeElement(DOCUMENT, "A web page", has_value=True, read_only=True, has_text=True),
        )
        == []
    )
    same = (5, 5, 50, 20)
    controls = read(client, FakeElement(BUTTON, "a", same), FakeElement(BUTTON, "b", same))
    assert [c.name for c in controls] == ["a"]


@pytest.mark.parametrize(
    ("element", "editable", "multiline"),
    [
        (FakeElement(DOCUMENT, "Text", has_text=True), True, True),
        (FakeElement(EDIT, "", has_value=True), True, False),
        (FakeElement(EDIT, "Chat", has_value=True, aria="multiline=true;x=1"), True, True),
        (FakeElement(EDIT, "Fixed", has_value=True, read_only=True), False, False),
        (FakeElement(EDIT, "Terminal 1", has_value=True), False, False),
        (FakeElement(EDIT, "x", has_value=True, class_name="xterm-helper"), False, False),
    ],
)
def test_text_fields(
    client: FakeClient, element: FakeElement, editable: bool, multiline: bool
) -> None:
    (control,) = read(client, element)
    assert (control.editable, control.multiline) == (editable, multiline)
    assert control.name


def test_the_list_is_bounded(client: FakeClient) -> None:
    client.elements = [FakeElement(BUTTON, f"b{i}" + "x" * 200) for i in range(100)]
    reading = ScreenReader().read(1)
    assert len(reading.controls) == uia.MAX_CONTROLS and reading.more
    assert all(len(c.name) <= 80 for c in reading.controls)


def test_a_browser_gets_time_to_describe_its_page(client: FakeClient) -> None:
    client.class_name = "Chrome_WidgetWin_1"

    def load() -> None:
        if client.finds == 3:
            client.elements = [
                FakeElement(DOCUMENT, "Page", has_value=True, read_only=True),
                FakeElement(BUTTON, "Buy"),
            ]

    client.on_find = load
    assert [c.name for c in ScreenReader().read(1).controls] == ["Buy"]
    assert client.finds == 3


def test_a_hung_program_does_not_block_jarvis(
    client: FakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(uia, "_READ_S", 0.05)
    release = threading.Event()

    def hang() -> None:
        release.wait(5)

    client.on_find = hang
    reader = ScreenReader()
    with pytest.raises(TimeoutError, match="too long"):
        reader.read(1)
    with pytest.raises(TimeoutError, match="still blocking"):
        reader.read(1)
    release.set()
    monkeypatch.setattr(uia, "_READ_S", 1.5)
    for _ in range(200):
        if not reader._free.locked():
            break
        threading.Event().wait(0.01)
    assert reader.read(1).controls == []


@pytest.mark.parametrize("error", [COMError(-1, "x", (None,) * 5), OSError(), ValueError()])
def test_an_error_becomes_an_os_error(client: FakeClient, error: Exception) -> None:
    def fail() -> None:
        raise error

    client.on_find = fail
    reader = ScreenReader()
    with pytest.raises(OSError):
        reader.read(1)
    client.on_find = lambda: None
    assert reader.read(1).controls == []


@pytest.mark.parametrize(
    ("properties", "pattern"),
    [
        ({"invoke": True, "toggle": True}, 10000),
        ({"toggle": True, "select": True}, 10015),
        ({"select": True}, 10010),
        ({}, None),
    ],
)
def test_pressing_uses_one_pattern(
    client: FakeClient, properties: dict[str, Any], pattern: int | None
) -> None:
    element = FakeElement(BUTTON, "Go", **properties)
    client.elements = [element]
    reader = ScreenReader()
    (control,) = reader.read(1).controls
    assert reader.press(control) is (pattern is not None)
    assert element.done == ([(pattern,)] if pattern else [])


def test_an_old_control_cannot_be_used(client: FakeClient) -> None:
    client.elements = [FakeElement(BUTTON, "Go", invoke=True)]
    reader = ScreenReader()
    (old,) = reader.read(1).controls
    reader.read(1)
    with pytest.raises(OSError, match="earlier reading"):
        reader.press(old)
    assert client.elements[0].done == []


def test_text_and_cursor(client: FakeClient) -> None:
    field = FakeElement(EDIT, "Search", has_value=True)
    client.elements = [field]
    reader = ScreenReader()
    (control,) = reader.read(1).controls
    assert reader.set_text(control, "cats") and field.value == "cats"
    assert not reader.focus(control)
    client.focused = field
    assert reader.focus(control)


def _word(text: str, x: int, y: int = 0) -> Text:
    return Text(text=text, x=x, y=y, width=8 * len(text), height=14)


def test_words_of_one_name_are_joined_and_buttons_stay_apart() -> None:
    words = [_word("STORE", 0), _word("Counter-Strike", 60), _word("2", 176)]
    assert [text.text for text in join_words(words)] == ["STORE", "Counter-Strike 2"]


@pytest.mark.parametrize(
    ("angle", "place"), [(0.0, (100, 40)), (1.5, (109, 27)), (-1.5, (91, 54)), (90.0, (973, -127))]
)
def test_places_in_a_straightened_picture_are_turned_back(
    angle: float, place: tuple[int, int]
) -> None:
    text = turn_back(Text(text="STORE", x=100, y=40, width=60, height=14), angle, 1300, 800)
    assert (text.x, text.y) == place and (text.width, text.height) == (60, 14)


def test_text_is_added_to_the_controls(monkeypatch: pytest.MonkeyPatch, client: FakeClient) -> None:
    client.elements = [FakeElement(BUTTON, "Store", (0, 0, 80, 20), invoke=True)]
    found = [
        _word("LIBRARY", 300),
        _word("STORE", 10),
        _word("...", 400),
        _word("4111 1111 1111 1111", 10, 90),
    ]
    monkeypatch.setattr(ocr, "read_picture", lambda *_: found)
    reader = ScreenReader()
    controls = reader.read(5, text=True).controls
    assert [(c.role, c.name) for c in controls] == [("button", "Store"), (TEXT, "LIBRARY")]
    assert len(reader.read(5).controls) == 1


def test_controls_are_enough_if_the_text_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, client: FakeClient
) -> None:
    def fail(*_: object) -> list[Text]:
        raise OSError

    monkeypatch.setattr(ocr, "read_picture", fail)
    reader = ScreenReader()
    client.elements = [FakeElement(BUTTON, "Store", (0, 0, 80, 20))]
    assert len(reader.read(5, text=True).controls) == 1
    client.elements = []
    with pytest.raises(OSError):
        reader.read(5, text=True)


@pytest.mark.parametrize(
    ("before", "later", "shown"), [([], [7], 7), ([3], [7, 3], 7), ([3], [3], 3)]
)
def test_an_opened_app_comes_to_the_front(
    monkeypatch: pytest.MonkeyPatch, before: list[int], later: list[int], shown: int
) -> None:
    raised: list[int] = []
    monkeypatch.setattr(windows, "_APP_ANSWERS_S", 0.05)
    monkeypatch.setattr(windows, "_APP_POLL_S", 0.01)
    monkeypatch.setattr(win32, "list_windows", lambda: later)
    monkeypatch.setattr(win32, "window_app", lambda _: "steam.exe")
    monkeypatch.setattr(win32, "foreground_window", lambda: 99)
    monkeypatch.setattr(win32, "focus_window", raised.append)
    windows._bring_up({"steam.exe"}, before)
    assert raised == [shown]


def test_the_picture_does_not_bring_back_what_a_field_keeps_private(
    monkeypatch: pytest.MonkeyPatch, client: FakeClient
) -> None:
    client.elements = [
        FakeElement(EDIT, "Password", (0, 0, 200, 20), password=True),
        FakeElement(EDIT, "CVV", (0, 50, 200, 20), has_value=True, text="123"),
    ]
    found = [_word("hunter2pass", 10), _word("123", 10, 52), _word("Pay", 10, 90)]
    monkeypatch.setattr(ocr, "read_picture", lambda *_: found)
    controls = ScreenReader().read(5, text=True).controls
    assert [c.name for c in controls if c.role == TEXT] == ["Pay"]


def test_a_word_is_found_again_as_long_as_its_place_looks_the_same(
    monkeypatch: pytest.MonkeyPatch, client: FakeClient
) -> None:
    monkeypatch.setattr(ocr, "read_picture", lambda *_: [_word("LIBRARY", 300, 50)])
    reader = ScreenReader()
    (word,) = reader.read(5, text=True).controls
    client.picture = client.picture.copy()
    client.picture[400:, :] = 255
    assert reader.find_again(5, word) == word
    client.picture = client.picture.copy()
    client.picture[50:64, 300:356] = 200
    assert reader.find_again(5, word) is None


def test_a_control_is_found_again_where_it_is_now(client: FakeClient) -> None:
    button = FakeElement(BUTTON, "Store", (0, 0, 80, 20), invoke=True)
    client.elements = [button]
    reader = ScreenReader()
    (store,) = reader.read(5).controls
    assert reader.find_again(5, store) == store
    button.box = (0, 100, 80, 20)
    moved = reader.find_again(5, store)
    assert moved and (moved.y, moved.handle) == (100, store.handle) and reader.press(moved)
    button.box = (0, 5000, 80, 20)
    assert reader.find_again(5, store) is None


def test_a_change_is_seen_except_where_the_pointer_is(
    monkeypatch: pytest.MonkeyPatch, client: FakeClient
) -> None:
    monkeypatch.setattr(ocr, "read_picture", lambda *_: [_word("LIBRARY", 300, 50)])
    reader = ScreenReader()
    (word,) = reader.read(5, text=True).controls
    assert reader.has_changed(5, word) is False
    client.picture = client.picture.copy()
    client.picture[45:70, 295:360] = 90
    assert reader.has_changed(5, word) is False and reader.has_changed(5, None) is True
    client.picture[300:500, :] = 90
    assert reader.has_changed(5, word) is True
    assert reader.has_changed(6, word) is None


def test_a_browser_without_a_page_is_waited_for_only_once(
    monkeypatch: pytest.MonkeyPatch, client: FakeClient
) -> None:
    monkeypatch.setattr(uia, "_PAGE_READY_S", 0.05)
    monkeypatch.setattr(uia, "_POLL_S", 0.01)
    client.class_name = "Chrome_WidgetWin_1"
    reader = ScreenReader()
    reader.read(5)
    first = client.finds
    reader.read(5)
    assert first > 1 and client.finds == first + 1


def test_one_other_digit_is_another_text(
    monkeypatch: pytest.MonkeyPatch, client: FakeClient
) -> None:
    monkeypatch.setattr(ocr, "read_picture", lambda *_: [_word("report 3", 300, 50)])
    reader = ScreenReader()
    (word,) = reader.read(5, text=True).controls
    client.picture = client.picture.copy()
    client.picture[55:58, 340:342] = 120
    assert reader.find_again(5, word) is None


def test_old_text_is_not_compared_with_a_newer_picture(
    monkeypatch: pytest.MonkeyPatch, client: FakeClient
) -> None:
    monkeypatch.setattr(ocr, "read_picture", lambda *_: [_word("Archive", 300, 50)])
    reader = ScreenReader()
    (word,) = reader.read(5, text=True).controls
    client.picture = np.full_like(client.picture, 200)
    reader.read(5, text=True)
    assert reader.find_again(5, word) is None


def test_a_hanging_recognition_is_not_started_again(
    monkeypatch: pytest.MonkeyPatch, client: FakeClient
) -> None:
    release, started = threading.Event(), list[int]()

    def hang(*_: object) -> list[ocr.Text]:
        started.append(1)
        release.wait(5)
        return []

    monkeypatch.setattr(ocr, "read_picture", hang)
    monkeypatch.setattr(uia, "_READ_TEXT_S", 0.05)
    monkeypatch.setattr(uia, "_READ_S", 0.1)
    client.elements = [FakeElement(BUTTON, "Store", (0, 0, 80, 20), invoke=True)]
    reader = ScreenReader()
    for _ in range(2):
        assert [c.name for c in reader.read(5, text=True).controls] == ["Store"]
    assert started == [1]
    release.set()


class FakePage:
    """A part of a web page. Knows its own marks and what is inside."""

    def __init__(self, *inside: "FakePage", **marks: object) -> None:
        self.inside = inside
        self.marks = {str(key).removeprefix("p"): value for key, value in marks.items()}
        self.CurrentClassName = self.marks.get("30012", "")
        self.CachedBoundingRectangle = rect(0, 0, 40, 40)

    def _all(self) -> list["FakePage"]:
        return [found for part in self.inside for found in (part, *part._all())]

    def FindAll(self, scope: int, condition: tuple[int, object]) -> Any:  # noqa: N802
        wanted: Any = str_free(condition)

        def fits(part: "FakePage") -> bool:
            marks = {"30022": False} | part.marks
            return all(marks.get(str(number)) == value for number, value in wanted)

        found = [part for part in self._all() if fits(part)]
        return SimpleNamespace(Length=len(found), GetElement=found.__getitem__)

    def FindFirst(self, scope: int, condition: tuple[int, object]) -> "FakePage | None":  # noqa: N802
        found = self.FindAll(scope, condition)
        return found.GetElement(0) if found.Length else None

    def FindAllBuildCache(self, scope: int, condition: Any, _: object) -> Any:  # noqa: N802
        return self.FindAll(scope, condition)

    def GetCurrentPropertyValue(self, number: int) -> object:  # noqa: N802
        return self.marks.get(str(number), "")

    GetCachedPropertyValue = GetCurrentPropertyValue


def _button(name: str, marks: str = "", width: int = 40, height: int = 40) -> FakePage:
    button = FakePage(p30003=BUTTON, p30005=name, p30012=marks)
    button.CachedBoundingRectangle = rect(0, 0, width, height)
    return button


def _player(client: FakeClient, address: str, *inside: FakePage) -> uia.Player | None:
    extension = FakePage(_button("Extension"), p30003=DOCUMENT, p30045="chrome://x")
    page = FakePage(*inside, p30003=DOCUMENT, p30045=address)
    hidden = FakePage(p30003=DOCUMENT, p30045="https://www.youtube.com/watch?v=old", p30022=True)
    window = FakePage(_button("Reload"), extension, hidden, page)
    client.ElementFromHandle = lambda _: window  # type: ignore[method-assign, assignment, return-value]
    return ScreenReader().read_player(5)


@pytest.mark.parametrize(
    ("marks", "playing"),
    [
        ("playing-mode", True),
        ("ad-showing playing-mode", True),
        ("playing-mode unstarted-mode", False),
        ("paused-mode", False),
        ("ended-mode", False),
        ("buffering-mode paused-mode", None),
        ("", None),
    ],
)
def test_the_video_player_is_found_in_any_language(
    client: FakeClient, marks: str, playing: bool | None
) -> None:
    video = FakePage(
        _button("Weiter", "ytp-button"),
        _button("Wiedergeben (k)", "ytp-play-button ytp-button"),
        p30011="movie_player",
        p30012=f"html5-video-player {marks}",
    )
    found = _player(client, "https://www.youtube.com/watch?v=x", _button("Menü"), video)
    assert found and found.playing is playing
    assert found.button and found.button.name == "Wiedergeben (k)"


def test_the_first_song_is_found_on_spotify(client: FakeClient) -> None:
    library = FakePage(_button("Library"), p30101="row")
    songs = [
        # For a song, this one opens its page.
        _button("Card", width=325, height=247),
        _button("Menu", width=17, height=33),
        _button("Best match"),
        FakePage(p30101="row"),
        FakePage(_button("Song 1"), _button("Like"), p30101="row"),
    ]
    main = FakePage(*songs, p30157=80002)
    for path, wanted in (("search/queen", "Best match"), ("collection/tracks", "Song 1")):
        found = _player(client, f"https://open.spotify.com/{path}", library, main)
        assert found and found.playing is None
        assert found.button and found.button.name == wanted


def test_the_tab_in_front_is_read_even_if_an_older_one_comes_first(
    client: FakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def tab(name: str) -> FakePage:
        main = FakePage(_button(f"Play {name}"), p30157=80002)
        address = f"https://open.spotify.com/search/{name}"
        return FakePage(main, p30003=DOCUMENT, p30005=f"{name} | Spotify", p30045=address)

    window = FakePage(FakePage(p30003=DOCUMENT), tab("old"), tab("new"))
    client.ElementFromHandle = lambda _: window  # type: ignore[method-assign, assignment, return-value]
    monkeypatch.setattr(win32, "window_title", lambda _: "new | Spotify – Browser")
    found = ScreenReader().read_player(5)
    assert found and found.button and found.button.name == "Play new"


def test_other_pages_have_no_player(client: FakeClient) -> None:
    for address in ("https://example.com/watch?v=x", "https://www.youtube.com.evil.com/watch?v=x"):
        assert _player(client, address, _button("Play")) == uia.Player(address=address)
    assert _player(client, "", _button("Play")) is None
