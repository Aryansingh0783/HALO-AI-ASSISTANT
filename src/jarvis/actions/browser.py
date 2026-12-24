"""Opening web addresses and videos in the default browser."""

import re
import time
from collections.abc import Callable
from typing import Any

from pydantic import Field, HttpUrl, field_validator

from jarvis.actions.desktop import is_off_limits
from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.text import is_plain_line
from jarvis.actions.windows import OSBackend, WindowInfo
from jarvis.safety.policy import RiskTier
from jarvis.services import youtube

_LETTERS = re.compile(r"[\W_]+")
_PLAY = ("Play (k)", "Play keyboard shortcut k")
_PAUSE = ("Pause (k)", "Pause keyboard shortcut k")
_UNREAD = re.compile(r"^\(\d+\) ")
_PAGE_S = 12.0
# By then a new tab has replaced the title of the one before it.
_NEW_TAB_S = 3.0
_LOOK_S = 0.3
# A video that starts by itself also shows "Play" while it loads.
_STILL_PAUSED_S = 1.0


def open_url_spec(backend: OSBackend) -> ToolSpec[Any]:
    class OpenUrlParams(ToolParams):
        url: HttpUrl = Field(description="Full address starting with https:// or http://")

        @field_validator("url")
        @classmethod
        def _refuse_login(cls, value: HttpUrl) -> HttpUrl:
            # "https://bank.com@evil.com" opens evil.com.
            if value.username is not None or value.password is not None:
                raise ValueError("must not contain a user name or password")
            return value

    def run(params: OpenUrlParams) -> ActionResult:
        backend.open_with_default_app(str(params.url))
        return ActionResult(ok=True, message=f"Asked Windows to open {params.url.host}.")

    return ToolSpec(
        name="open_url",
        description="Open a web address in the default browser.",
        params=OpenUrlParams,
        tier=RiskTier.LOW,
        handler=run,
        # Only the site counts, because the rest of an address can carry data out.
        irreversible="The website learns this address, which cannot be taken back.",
    )


def _letters(text: str) -> str:
    return _LETTERS.sub("", text.casefold())


def _windows_with(backend: OSBackend, title: str) -> dict[int, WindowInfo]:
    """Return the windows whose page has this title."""
    wanted = f"{_letters(title)}youtube"[:40]
    return {
        window.id: window
        for window in backend.windows()
        if _letters(_UNREAD.sub("", window.title)).startswith(wanted) and not is_off_limits(window)
    }


def _start_video(
    backend: OSBackend, title: str, before: set[int], cancelled: Callable[[], bool]
) -> bool:
    """Press play once the page is there, if the browser did not start the video by itself.

    `before` has the windows that showed this title already, so that they are not mistaken for it.
    """
    started = time.monotonic()
    paused: tuple[int, float] | None = None
    while not cancelled() and time.monotonic() - started < _PAGE_S:
        time.sleep(_LOOK_S)
        pages = _windows_with(backend, title)
        before &= pages.keys()
        front = backend.active_window()
        if front in before and time.monotonic() - started > _NEW_TAB_S:
            before.discard(front)
        new = [window for window in pages if window not in before]
        page = front if front in new else next(iter(new), None)
        try:
            buttons = backend.read_controls(page, names=(*_PLAY, *_PAUSE)).controls if page else []
            if any(button.name in _PAUSE for button in buttons):
                return True
            now = time.monotonic()
            if not page or not buttons:
                paused = None
            elif paused is None or paused[0] != page:
                paused = page, now
            elif now - paused[1] >= _STILL_PAUSED_S and not cancelled():
                paused = None
                backend.press_control(buttons[0])
        except OSError:
            paused = None
    return False


def play_video_spec(
    backend: OSBackend, cancelled: Callable[[], bool], *, presses_play: bool
) -> ToolSpec[Any]:
    """`presses_play` is whether Jarvis may use the controls of windows."""

    class PlayVideoParams(ToolParams):
        query: str = Field(
            min_length=1, max_length=200, description="What to play, as words for a search."
        )

        @field_validator("query")
        @classmethod
        def _require_plain(cls, value: str) -> str:
            value = value.strip()
            if not value or not is_plain_line(value):
                raise ValueError("must be one line of plain text")
            return value

    def run(params: PlayVideoParams) -> ActionResult:
        video = youtube.find_video(params.query, cancelled)
        if video is None:
            backend.open_with_default_app(youtube.results_url(params.query))
            return ActionResult(
                ok=True,
                message="Opened the YouTube results, but could not tell which video is first. "
                "Nothing is playing yet.",
            )
        before = set(_windows_with(backend, video.title)) if presses_play else set()
        backend.open_with_default_app(video.url)
        if not presses_play:
            return ActionResult(
                ok=True,
                message=f"Opened {video.title} on YouTube. Some browsers wait for a click on play.",
            )
        if _start_video(backend, video.title, before, cancelled):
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
        params=PlayVideoParams,
        tier=RiskTier.LOW,
        handler=run,
        outside_text=True,
        irreversible="YouTube learns these words, which cannot be taken back.",
    )
