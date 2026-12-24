"""Playing videos from YouTube and music from Spotify in the default browser."""

import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from pydantic import Field, field_validator

from jarvis.actions.desktop import is_off_limits
from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.text import is_plain_line
from jarvis.actions.uia import Player
from jarvis.actions.windows import OSBackend
from jarvis.safety.policy import RiskTier
from jarvis.services import youtube

_PAGE_S = 12.0
# By then a new tab has replaced the page of the one before it.
_NEW_TAB_S = 3.0
_LOOK_S = 0.3
# A video that starts by itself is also paused while it loads.
_STILL_PAUSED_S = 1.0
_PRESS_WORKS_S = 2.0
_SONG_STARTS_S = 5.0
# A browser describes a page only after somebody asked for it.
_DESCRIBED_S = 1.0
_SPOTIFY = "https://open.spotify.com"
_STOPPED = ActionResult(ok=False, message="Stopped before anything was opened.")
# What a browser adds to the title of a page.
_BROWSER = re.compile(" [-–—] ")
_LIKED = re.compile(
    r"(?:all (?:of )?)?(?:(?:my |the )?(?:liked|saved|favou?rite) (?:songs?|music|tracks?)"
    r"|my (?:likes|favou?rites))(?: playlist)?",
    re.I,
)


class _OpenedPage:
    """The page that is about to be opened, in whichever browser window it appears."""

    def __init__(
        self, backend: OSBackend, titles: tuple[str, ...], is_it: Callable[[Player], bool]
    ) -> None:
        """`titles` are parts of a window title that make it worth a look."""
        self._backend = backend
        self._titles = titles
        self._is_it = is_it
        # So that a window that shows the same page already is not mistaken for the new one.
        deadline = time.monotonic() + _DESCRIBED_S
        pages, unread = self._find()
        while unread and time.monotonic() < deadline:
            time.sleep(_LOOK_S)
            pages, unread = self._find()
        self._before = pages.keys() | unread
        self._titles_before = self._window_titles()
        self._raised: set[int] = set()
        self._started = time.monotonic()

    def look(self) -> tuple[int, Player] | None:
        """Return the window with the page and its player, once it is there."""
        pages, unread = self._find()
        self._raise_hidden(unread)
        self._before &= pages.keys() | unread
        front = self._backend.active_window()
        if front in self._before and time.monotonic() - self._started > _NEW_TAB_S:
            self._before.discard(front)
        new = [window for window in pages if window not in self._before]
        window = front if front in new else next(iter(new), None)
        return (window, pages[window]) if window is not None else None

    def _window_titles(self) -> dict[int, str]:
        return {window.id: window.title for window in self._backend.windows()}

    def _raise_hidden(self, unread: set[int]) -> None:
        """Show the window of the new page, as a browser describes no page that is covered."""
        titles = self._window_titles()
        for window in unread - self._raised:
            # The page of a window with the same title as before may be an old one.
            if titles.get(window) == self._titles_before.get(window):
                continue
            self._raised.add(window)
            if self._backend.foreground_window() != window:
                self._backend.focus_window(window)

    def title(self, window: int) -> str:
        """Return the title of the window, or nothing if it shows another page by now."""
        for shown in self._backend.windows():
            if shown.id == window and not is_off_limits(shown):
                player = self._read(window)
                return shown.title if player and self._is_it(player) else ""
        return ""

    def _read(self, window: int) -> Player | None:
        try:
            return self._backend.read_player(window)
        except OSError:
            return None

    def _find(self) -> tuple[dict[int, Player], set[int]]:
        """Return the windows with the page, and those that did not tell what they show."""
        found: dict[int, Player] = {}
        unread: set[int] = set()
        for window in self._backend.windows():
            title = window.title.casefold()
            if is_off_limits(window) or not any(part in title for part in self._titles):
                continue
            player = self._read(window.id)
            if player is None:
                unread.add(window.id)
            elif self._is_it(player):
                found[window.id] = player
        return found, unread


def _start_video(backend: OSBackend, page: _OpenedPage, cancelled: Callable[[], bool]) -> bool:
    """Press play once the page is there, if the browser did not start the video by itself."""
    started = time.monotonic()
    paused: tuple[int, float] | None = None
    while not cancelled() and time.monotonic() - started < _PAGE_S:
        time.sleep(_LOOK_S)
        found = page.look()
        if found is None or found[1].playing is None or found[1].button is None:
            paused = None
            continue
        window, player = found
        if player.playing:
            return True
        now = time.monotonic()
        if paused is None or paused[0] != window:
            paused = window, now
        elif now - paused[1] >= _STILL_PAUSED_S and not cancelled():
            _press(backend, player)
            # The button takes a moment, and a second press would stop the video again.
            paused = window, now + _PRESS_WORKS_S
    return False


def _start_song(
    backend: OSBackend, page: _OpenedPage, cancelled: Callable[[], bool]
) -> tuple[bool, str]:
    """Press play once. Return whether it was pressed, and the song if one then plays."""
    started = time.monotonic()
    ready: tuple[int, str] | None = None
    while not cancelled() and time.monotonic() - started < _PAGE_S:
        time.sleep(_LOOK_S)
        found = page.look()
        if found is None or found[1].button is None:
            ready = None
            continue
        window, button = found[0], found[1].button
        # The list can still change while it loads.
        if ready != (window, button.name):
            ready = window, button.name
            continue
        before = page.title(window)
        # That was a new reading, after which the button of the last one cannot be pressed.
        found = page.look()
        if found is None or found[0] != window or found[1].button is None:
            ready = None
            continue
        if cancelled() or not _press(backend, found[1]):
            return False, ""
        pressed = time.monotonic()
        was_playing = "•" in before
        while not cancelled() and time.monotonic() - pressed < _SONG_STARTS_S:
            time.sleep(_LOOK_S)
            title = page.title(window)
            # The page is called "song • artist" while it plays, in every language.
            if title != before and "•" in title:
                song, artist = title.split("•", 1)
                return True, f"{song.strip()} by {_BROWSER.split(artist)[0].strip()}"
            if title and was_playing and "•" not in title and (again := page.look()):
                # It was already playing, so that press has paused it.
                was_playing, before = False, title
                if not cancelled():
                    _press(backend, again[1])
        return True, ""
    return False, ""


def _press(backend: OSBackend, player: Player) -> bool:
    try:
        return player.button is not None and backend.press_control(player.button)
    except OSError:
        # It may have been pressed.
        return True


def _require_plain(value: str) -> str:
    value = value.strip()
    if not value or not is_plain_line(value):
        raise ValueError("must be one line of plain text")
    return value


class _PlayParams(ToolParams):
    query: str = Field(
        min_length=1, max_length=200, description="What to play, as words for a search."
    )

    _plain = field_validator("query")(_require_plain)


def play_video_spec(backend: OSBackend, cancelled: Callable[[], bool]) -> ToolSpec[Any]:
    def run(params: _PlayParams) -> ActionResult:
        video = youtube.find_video(params.query, cancelled)
        if video is None:
            backend.open_with_default_app(youtube.results_url(params.query))
            return ActionResult(
                ok=True,
                message="Opened the YouTube results, but could not tell which video is first. "
                "Nothing is playing yet.",
            )

        def is_it(player: Player) -> bool:
            return parse_qs(urlsplit(player.address).query).get("v") == [video.id]

        page = _OpenedPage(backend, ("youtube",), is_it)
        if cancelled():
            return _STOPPED
        backend.open_with_default_app(video.url)
        if _start_video(backend, page, cancelled):
            return ActionResult(ok=True, message=f"Playing {video.title} on YouTube.")
        return ActionResult(
            ok=True,
            message=f"Opened {video.title} on YouTube, but could not tell whether it is playing.",
        )

    return ToolSpec(
        name="play_video",
        description=(
            "Play a video, song or kind of music on YouTube: finds the best match, opens it and "
            'starts it. Use this instead of open_url for "play this song", "put on some jazz" and '
            '"show me a video about that". For "play the first one" after a search, use the words '
            "of that search."
        ),
        params=_PlayParams,
        tier=RiskTier.LOW,
        handler=run,
        outside_text=True,
        irreversible="YouTube learns these words, which cannot be taken back.",
    )


def play_on_spotify_spec(backend: OSBackend, cancelled: Callable[[], bool]) -> ToolSpec[Any]:
    def run(params: _PlayParams) -> ActionResult:
        # A slash would end the search in the address.
        words = " ".join(params.query.replace("/", " ").split())
        liked = _LIKED.fullmatch(words) is not None
        path = "/collection/tracks" if liked else f"/search/{quote(words, safe='')}"
        what = "your liked songs" if liked else words

        def is_it(player: Player) -> bool:
            # Some countries get "/intl-de" in front.
            return unquote(urlsplit(player.address).path).endswith(unquote(path))

        page = _OpenedPage(backend, ("spotify", "•"), is_it)
        if cancelled():
            return _STOPPED
        backend.open_with_default_app(_SPOTIFY + path)
        pressed, song = _start_song(backend, page, cancelled)
        if song:
            return ActionResult(ok=True, message=f"Playing {song} on Spotify.")
        login = "Spotify only plays if you are logged in to open.spotify.com in your browser."
        if pressed:
            message = f"Pressed play for {what} on Spotify, but no song has started yet. {login}"
        else:
            message = f"Opened {what} on Spotify, but found nothing to play there. {login}"
        return ActionResult(ok=True, message=message)

    return ToolSpec(
        name="play_on_spotify",
        description=(
            "Only when they say Spotify: play a song, artist, album or playlist there. Otherwise "
            'use play_video. For their own liked songs, the query is "liked songs". To pause or '
            "skip, use press_media_key."
        ),
        params=_PlayParams,
        tier=RiskTier.LOW,
        handler=run,
        outside_text=True,
        irreversible="Spotify learns these words, which cannot be taken back.",
    )
