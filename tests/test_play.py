import time
from collections.abc import Callable

import pytest

from jarvis.actions.play import play_on_spotify_spec, play_video_spec
from jarvis.actions.registry import ActionResult
from jarvis.actions.uia import Control, Player
from jarvis.actions.windows import WindowInfo
from jarvis.brain.provider import RequestCancelled
from jarvis.services import youtube
from jarvis.services.youtube import Video
from tests.conftest import NOTEPAD, FakeBackend

VIDEO = Video(id="abcdefghijk", title="Lofi beats | 1 hour")
# YouTube translates titles, so the page can have another one.
PAGE = WindowInfo(id=70, app="opera.exe", title="Lofi-Musik - YouTube", accessible_name="x")
OTHER = PAGE.model_copy(update={"id": 71, "title": "Another song - YouTube"})
SEARCH = PAGE.model_copy(update={"id": 80, "title": "Search for queen | Spotify - Opera"})
BUTTON = Control(handle=1, role="button", name="Wiedergeben", x=0, y=0, width=20, height=20)
NEVER: Callable[[], bool] = lambda: False  # noqa: E731


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(youtube, "find_video", lambda *_: VIDEO)
    return now


def _video(playing: bool | None, address: str = f"{VIDEO.url}&t=1s") -> Player:
    return Player(address=address, playing=playing, button=BUTTON)


def _opens(backend: FakeBackend, page: WindowInfo) -> None:
    real_open = backend.open_with_default_app

    def open_page(target: str) -> None:
        real_open(target)
        backend.open_windows = [w for w in backend.open_windows if w.id != page.id] + [page]

    backend.open_with_default_app = open_page  # type: ignore[method-assign]


def _play(backend: FakeBackend, cancelled: Callable[[], bool] = NEVER) -> ActionResult:
    spec = play_video_spec(backend, cancelled)
    return spec.handler(spec.params(query="lofi"))


def _spotify(
    backend: FakeBackend, query: str = "queen", cancelled: Callable[[], bool] = NEVER
) -> ActionResult:
    spec = play_on_spotify_spec(backend, cancelled)
    return spec.handler(spec.params(query=query))


def test_play_is_pressed_if_the_browser_waits(backend: FakeBackend) -> None:
    backend.open_windows = [OTHER]
    backend.players = {OTHER.id: _video(True, "https://x"), PAGE.id: _video(False)}
    backend.on_press = lambda: backend.players.update({PAGE.id: _video(True)})
    _opens(backend, PAGE)
    assert _play(backend).message == f"Playing {VIDEO.title} on YouTube."
    assert backend.effects == [("open", VIDEO.url), ("press", "Wiedergeben")]


def test_a_video_that_starts_by_itself_is_not_paused(
    backend: FakeBackend, clock: list[float]
) -> None:
    def load() -> None:
        state = False if clock[0] < 1 else None if clock[0] < 4 else True
        backend.players = {PAGE.id: _video(state)}

    backend.on_read = load
    _opens(backend, PAGE)
    assert _play(backend).message.startswith("Playing")
    assert backend.effects == [("open", VIDEO.url)]


def test_a_browser_that_opens_behind_another_window_is_shown(backend: FakeBackend) -> None:
    # An older one that cannot be read either stays where it is.
    backend.open_windows = [NOTEPAD, OTHER]
    backend.foreground = NOTEPAD.id

    def load() -> None:
        if backend.foreground == PAGE.id:
            backend.players = {PAGE.id: _video(True)}

    backend.on_read = load
    _opens(backend, PAGE)
    assert _play(backend).message.startswith("Playing")
    assert backend.effects == [("open", VIDEO.url), ("focus", PAGE.id)]


def test_a_hidden_browser_is_shown_only_once(backend: FakeBackend) -> None:
    backend.refuses_focus = True
    _opens(backend, PAGE)
    assert "could not tell" in _play(backend).message
    assert backend.effects == [("open", VIDEO.url), ("focus", PAGE.id)]


def test_another_video_is_left_alone(backend: FakeBackend, clock: list[float]) -> None:
    backend.open_windows = [OTHER, NOTEPAD]
    backend.players = {OTHER.id: _video(False, "https://www.youtube.com/watch?v=zzzzzzzzzzz")}
    assert "could not tell" in _play(backend).message
    assert backend.effects == [("open", VIDEO.url)] and clock[0] < 13


def test_a_private_window_is_not_read(backend: FakeBackend) -> None:
    backend.players = {PAGE.id: _video(False)}
    _opens(backend, PAGE.model_copy(update={"accessible_name": None}))
    assert "could not tell" in _play(backend).message
    assert backend.reads == 0 and backend.effects == [("open", VIDEO.url)]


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
    backend.players = {PAGE.id: _video(True)}

    def load() -> None:
        if clock[0] > 5:
            backend.players[new.id] = _video(True)

    backend.on_read = load
    _opens(backend, new)
    assert _play(backend).message.startswith("Playing") and clock[0] > 5


def test_the_same_video_again_in_the_same_window(backend: FakeBackend, clock: list[float]) -> None:
    backend.open_windows = [PAGE]
    backend.foreground = PAGE.id
    backend.players = {PAGE.id: _video(True)}
    assert _play(backend).message.startswith("Playing") and 3 < clock[0] < 4


@pytest.mark.parametrize("play", [_play, _spotify])
def test_nothing_is_pressed_after_a_stop(
    backend: FakeBackend, clock: list[float], play: Callable[..., ActionResult]
) -> None:
    song = Player(address="https://open.spotify.com/search/queen", button=BUTTON)
    backend.players = {PAGE.id: _video(False), SEARCH.id: song}
    _opens(backend, PAGE if play is _play else SEARCH)
    limit = 1.2 if play is _play else 0.5
    stopped = [False]
    backend.on_read = lambda: stopped.__setitem__(0, clock[0] > limit)
    play(backend, cancelled=lambda: stopped[0])
    assert [effect[0] for effect in backend.effects] == ["open"]


@pytest.mark.parametrize("play", [_play, _spotify])
def test_nothing_opens_after_a_stop(
    backend: FakeBackend, play: Callable[..., ActionResult]
) -> None:
    backend.open_windows = [PAGE, SEARCH]
    stopped = [False]
    backend.on_read = lambda: stopped.__setitem__(0, True)
    assert not play(backend, cancelled=lambda: stopped[0]).ok
    assert backend.effects == []


def test_errors_start_the_wait_again(backend: FakeBackend, clock: list[float]) -> None:
    backend.players = {PAGE.id: _video(False)}
    _opens(backend, PAGE)
    pressed: list[float] = []
    backend.on_press = lambda: pressed.append(clock[0])
    backend.on_read = lambda: setattr(
        backend, "read_error", OSError() if 0.5 < clock[0] < 2 else None
    )
    _play(backend)
    assert pressed[0] > 3


@pytest.mark.parametrize(
    ("query", "path"),
    [
        ("Queen & AC/DC", "/search/Queen%20%26%20AC%20DC"),
        ("my liked songs", "/collection/tracks"),
        ("Liked Songs", "/collection/tracks"),
        ("all of my liked songs", "/collection/tracks"),
        ("my favorites", "/collection/tracks"),
        ("songs my dog liked", "/search/songs%20my%20dog%20liked"),
    ],
)
def test_a_song_is_started_on_spotify(backend: FakeBackend, query: str, path: str) -> None:
    address = f"https://open.spotify.com/intl-de{path}"
    backend.players = {SEARCH.id: Player(address=address, button=BUTTON)}
    _opens(backend, SEARCH)

    def start() -> None:
        title = "Song - Live • Some Artist - Personal - Browser"
        backend.open_windows = [SEARCH.model_copy(update={"title": title})]

    backend.on_press = start
    assert _spotify(backend, query).message == "Playing Song - Live by Some Artist on Spotify."
    opened = f"https://open.spotify.com{path}"
    assert backend.effects == [("open", opened), ("press", "Wiedergeben")]


def test_play_is_pressed_only_once_on_spotify(backend: FakeBackend, clock: list[float]) -> None:
    address = "https://open.spotify.com/search/queen"
    backend.players = {SEARCH.id: Player(address=address, button=BUTTON)}
    _opens(backend, SEARCH)
    message = _spotify(backend).message
    assert "no song has started" in message and "logged in" in message
    assert backend.effects.count(("press", "Wiedergeben")) == 1 and clock[0] < 7


def test_music_that_already_plays_goes_on(backend: FakeBackend) -> None:
    def titled(title: str) -> None:
        backend.open_windows = [SEARCH.model_copy(update={"title": title})]

    address = "https://open.spotify.com/search/queen"
    backend.players = {SEARCH.id: Player(address=address, button=BUTTON)}
    _opens(backend, SEARCH.model_copy(update={"title": "Song • Artist - Opera"}))
    titles = iter(["Search for queen | Spotify - Opera", "Song • Artist - Opera"])
    backend.on_press = lambda: titled(next(titles))
    assert _spotify(backend).message == "Playing Song by Artist on Spotify."


def test_the_title_of_another_tab_is_not_taken_for_a_song(backend: FakeBackend) -> None:
    address = "https://open.spotify.com/search/queen"
    backend.players = {SEARCH.id: Player(address=address, button=BUTTON)}
    _opens(backend, SEARCH)

    def switch_tab() -> None:
        backend.open_windows = [SEARCH.model_copy(update={"title": "Inbox • Work mail"})]
        backend.players = {SEARCH.id: Player(address="https://mail.example.com/")}

    backend.on_press = switch_tab
    assert "Inbox" not in _spotify(backend).message


def test_a_press_without_an_answer_may_have_worked(
    backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    address = "https://open.spotify.com/search/queen"
    backend.players = {SEARCH.id: Player(address=address, button=BUTTON)}
    _opens(backend, SEARCH)

    def hang(_: Control) -> bool:
        raise TimeoutError

    monkeypatch.setattr(backend, "press_control", hang)
    assert "Pressed play" in _spotify(backend).message


def test_an_old_window_that_does_not_answer_is_not_the_new_one(
    backend: FakeBackend, clock: list[float]
) -> None:
    backend.open_windows = [PAGE]

    def describe() -> None:
        backend.players = {} if clock[0] < 2 else {PAGE.id: _video(False)}

    backend.on_read = describe
    assert "could not tell" in _play(backend).message
    assert backend.effects == [("open", VIDEO.url)]


def test_another_spotify_page_is_left_alone(backend: FakeBackend) -> None:
    """Without a login the liked songs lead to the start page, which has other songs."""
    backend.players = {SEARCH.id: Player(address="https://open.spotify.com/", button=BUTTON)}
    _opens(backend, SEARCH)
    assert "logged in" in _spotify(backend, "liked songs").message
    assert [effect[0] for effect in backend.effects] == ["open"]


def test_the_search_must_be_plain(backend: FakeBackend) -> None:
    for spec in (play_video_spec(backend, NEVER), play_on_spotify_spec(backend, NEVER)):
        with pytest.raises(ValueError, match="plain text"):
            spec.params(query="a\nb")
