import json
import time
from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from jarvis.actions.browser import play_video_spec
from jarvis.actions.registry import ActionResult
from jarvis.actions.uia import Control, Reading
from jarvis.actions.windows import WindowInfo
from jarvis.brain.provider import RequestCancelled
from jarvis.services import youtube
from jarvis.services.youtube import Video, find_video
from tests.conftest import NOTEPAD, FakeBackend

# Before `no_real_pc` replaces it.
FIND = find_video
VIDEO = Video(id="abcdefghijk", title="Lofi beats | 1 hour 🎧")
PAGE = WindowInfo(
    id=70, app="opera.exe", title="(3) Lofi beats | 1 hour 🎧 - YouTube", accessible_name="x"
)
OTHER = PAGE.model_copy(update={"id": 71, "title": "Another song - YouTube"})


def _entry(video: str, title: str) -> str:
    text = json.dumps(title)
    return (
        f'{{"videoRenderer":{{"videoId":"{video}","thumbnail":{{"url":"x"}},'
        f'"title":{{"runs":[{{"text":{text}}}]}}}}}}'
    )


def _search(answer: Callable[[httpx2.Request], httpx2.Response]) -> Video | None:
    return FIND("lofi & more", transport=httpx2.MockTransport(answer))


def test_the_first_video_is_found() -> None:
    page = (
        '"hide":["videoRenderer","x"],'
        + _entry("abcdefghijk", 'A "quoted" \\ title 🎧')
        + _entry("zzzzzzzzzzz", "Second")
    )
    asked: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        asked.append(request)
        parts = [page.encode()[i : i + 7] for i in range(0, len(page.encode()), 7)]
        return httpx2.Response(200, content=iter(parts))

    found = _search(answer)
    assert found == Video(id="abcdefghijk", title='A "quoted" \\ title 🎧')
    assert asked[0].url.host == "www.youtube.com"
    assert asked[0].url.params["search_query"] == "lofi & more"
    assert "cookie" not in asked[0].headers


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(302, headers={"location": "https://consent.youtube.com/"}),
        httpx2.Response(200, text="nothing here"),
        httpx2.Response(200, text='{"videoRenderer":{"videoId":"abcdefghijk"}}'),
        httpx2.Response(500),
    ],
)
def test_no_video_is_not_an_error(response: httpx2.Response) -> None:
    assert _search(lambda _: response) is None


def test_no_connection_is_not_an_error() -> None:
    def fail(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("offline")

    assert _search(fail) is None


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(youtube, "find_video", lambda *_: VIDEO)
    return now


def _button(name: str) -> Control:
    return Control(handle=1, role="button", name=name, x=0, y=0, width=20, height=20)


def _play(backend: FakeBackend, *, presses_play: bool = True, **options: Any) -> ActionResult:
    cancelled = options.get("cancelled", lambda: False)
    page = options.get("page")
    if page:
        real_open = backend.open_with_default_app

        def open_page(target: str) -> None:
            real_open(target)
            backend.open_windows = [*backend.open_windows, page]

        backend.open_with_default_app = open_page  # type: ignore[method-assign]
    spec = play_video_spec(backend, cancelled, presses_play=presses_play)
    return spec.handler(spec.params(query="lofi"))


def test_play_is_pressed_if_the_browser_waits(backend: FakeBackend, clock: list[float]) -> None:
    backend.open_windows = [OTHER]
    backend.controls = [_button("Play (k)")]
    backend.on_press = lambda: setattr(backend, "controls", [_button("Pause keyboard shortcut k")])
    assert _play(backend, page=PAGE).message == f"Playing {VIDEO.title} on YouTube."
    assert backend.effects == [("open", VIDEO.url), ("press", "Play (k)")]


def test_a_video_that_starts_by_itself_is_not_paused(
    backend: FakeBackend, clock: list[float]
) -> None:
    backend.open_windows = [OTHER]

    def load() -> None:
        backend.controls = [_button("Play (k)" if clock[0] < 1 else "Pause (k)")]

    backend.on_read = load
    assert _play(backend, page=PAGE).message.startswith("Playing")
    assert backend.effects == [("open", VIDEO.url)]


def test_another_video_is_left_alone(backend: FakeBackend, clock: list[float]) -> None:
    backend.open_windows = [OTHER, NOTEPAD]
    backend.controls = [_button("Play (k)")]
    assert "could not tell" in _play(backend).message
    assert backend.effects == [("open", VIDEO.url)] and clock[0] < 13


def test_windows_are_left_alone_without_the_setting(
    backend: FakeBackend, clock: list[float]
) -> None:
    backend.open_windows = [OTHER]
    backend.controls = [_button("Play (k)")]
    assert _play(backend, page=PAGE, presses_play=False).message.startswith("Opened")
    assert backend.reads == 0


def test_the_results_open_if_no_video_was_found(
    backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(youtube, "find_video", lambda *_: None)
    assert "Nothing is playing yet" in _play(backend).message
    assert backend.effects == [("open", "https://www.youtube.com/results?search_query=lofi")]


def test_stopping_the_search_opens_nothing(
    backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stop(*_: object) -> None:
        raise RequestCancelled

    monkeypatch.setattr(youtube, "find_video", stop)
    with pytest.raises(RequestCancelled):
        _play(backend)
    assert backend.effects == []


def test_an_old_window_with_the_same_video_is_not_mistaken_for_the_new_one(
    backend: FakeBackend, clock: list[float]
) -> None:
    new = PAGE.model_copy(update={"id": 72})
    backend.open_windows = [PAGE]
    backend.controls = [_button("Pause (k)")]
    read: list[int] = []
    read_controls = backend.read_controls

    def remember(window: int, **options: Any) -> Reading:
        read.append(window)
        return read_controls(window, **options)

    backend.read_controls = remember  # type: ignore[method-assign]
    assert _play(backend, page=new).message.startswith("Playing")
    assert read == [new.id]


def test_the_same_video_again_in_the_same_window(backend: FakeBackend, clock: list[float]) -> None:
    backend.open_windows = [PAGE]
    backend.foreground = PAGE.id
    backend.controls = [_button("Pause (k)")]
    assert _play(backend).message.startswith("Playing") and 3 < clock[0] < 4


def test_nothing_is_pressed_after_a_stop(backend: FakeBackend, clock: list[float]) -> None:
    backend.open_windows = [OTHER]
    backend.controls = [_button("Play (k)")]
    stopped = [False]
    backend.on_read = lambda: stopped.__setitem__(0, clock[0] > 1.2)
    _play(backend, page=PAGE, cancelled=lambda: stopped[0])
    assert backend.effects == [("open", VIDEO.url)]


def test_errors_start_the_wait_again(backend: FakeBackend, clock: list[float]) -> None:
    backend.open_windows = [OTHER]
    backend.controls = [_button("Play (k)")]
    pressed: list[float] = []
    backend.on_press = lambda: pressed.append(clock[0])
    backend.on_read = lambda: setattr(
        backend, "read_error", OSError() if 0.5 < clock[0] < 2 else None
    )
    _play(backend, page=PAGE)
    assert pressed[0] > 3
