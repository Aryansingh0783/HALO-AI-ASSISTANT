import json
from collections.abc import Callable

import httpx2
import pytest

from jarvis.services.youtube import Video, find_video

# Before `no_real_pc` replaces it.
FIND = find_video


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
