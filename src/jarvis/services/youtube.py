"""Finds a video on YouTube without a browser, a key or an account."""

import json
import re
import time
from collections.abc import Callable

import httpx2
from pydantic import BaseModel

from jarvis.brain.interrupt import interruptible
from jarvis.brain.provider import never_cancelled

_URL = "https://www.youtube.com/results"
_ONLY_VIDEOS = "EgIQAQ=="
_LIMIT_S = 5.0
_MAX_PAGE = 4 * 1024 * 1024
_VIDEO = re.compile(
    rb'"videoRenderer":\{"videoId":"([\w-]{11})"(?:(?!"videoRenderer":).)*?'
    rb'"title":\{"runs":\[\{"text":("(?:[^"\\]|\\.)*")',
    re.S,
)


class Video(BaseModel):
    id: str
    # Written by a stranger.
    title: str

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.id}"


def results_url(query: str) -> str:
    return str(httpx2.URL(_URL, params={"search_query": query}))


def find_video(
    query: str,
    cancelled: Callable[[], bool] = never_cancelled,
    transport: httpx2.BaseTransport | None = None,
) -> Video | None:
    """Return the first video for this search, or None if that did not work in time."""
    return interruptible(lambda: _find(query, transport), cancelled)


def _find(query: str, transport: httpx2.BaseTransport | None) -> Video | None:
    deadline = time.monotonic() + _LIMIT_S
    page = bytearray()
    searched = 0
    try:
        with (
            httpx2.Client(timeout=_LIMIT_S, follow_redirects=False, transport=transport) as client,
            client.stream(
                "GET",
                _URL,
                params={"search_query": query, "sp": _ONLY_VIDEOS},
                headers={"Accept-Language": "en"},
            ) as response,
        ):
            if response.status_code != 200:
                return None
            for part in response.iter_bytes():
                page += part
                # The page is large, so it is left as soon as the first video is there.
                start = page.find(b'"videoRenderer":{', searched)
                if start >= 0 and (match := _VIDEO.search(page, start)):
                    return Video(id=match[1].decode(), title=_text(match[2]))
                searched = start if start >= 0 else max(0, len(page) - 20)
                if len(page) > _MAX_PAGE or time.monotonic() > deadline:
                    return None
    except (httpx2.HTTPError, ValueError):
        return None
    return None


def _text(quoted: bytes) -> str:
    text = json.loads(quoted.decode("utf-8", "replace"))
    return " ".join(str(text).encode("utf-8", "replace").decode().split())[:200]
