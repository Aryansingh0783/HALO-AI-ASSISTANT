import base64
import json
import threading
from typing import Any

import httpx2
import pytest

from jarvis.brain.provider import LLMError, RequestCancelled
from jarvis.services.studio import create_image

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nrest").decode()
JPEG = base64.b64encode(b"\xff\xd8\xffrest").decode()


def _picture(data: str = PNG, kind: str | None = "image/png") -> dict[str, Any]:
    inline = {"data": data} | ({"mimeType": kind} if kind else {})
    parts = [{"text": "Here it is."}, {"inlineData": inline}]
    return {"candidates": [{"content": {"parts": parts}}]}


class Google:
    def __init__(self, reply: object, status: int = 200) -> None:
        self.reply = reply
        self.status = status
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return httpx2.Response(self.status, json=self.reply)

    def create(
        self,
        prompt: str = "a lamp",
        ratio: str = "16:9",
        size: str = "1K",
        reference: str | None = None,
        key: str = "g-key",
    ) -> str:
        transport = httpx2.MockTransport(self)
        return create_image(key, prompt, ratio, size, reference, transport=transport)


def test_a_picture_is_created() -> None:
    google = Google(_picture())
    reference = f"data:image/png;base64,{PNG}"
    assert google.create(reference=reference) == reference
    (request,) = google.requests
    assert request.url.host == "generativelanguage.googleapis.com"
    assert request.headers["x-goog-api-key"] == "g-key" and "g-key" not in str(request.url)
    body = json.loads(request.content)
    assert body["contents"] == [
        {"parts": [{"inlineData": {"mimeType": "image/png", "data": PNG}}, {"text": "a lamp"}]}
    ]
    assert body["generationConfig"] == {
        "responseModalities": ["IMAGE"],
        "imageConfig": {"aspectRatio": "16:9", "imageSize": "1K"},
    }


def test_a_missing_type_means_jpeg() -> None:
    assert Google(_picture(JPEG, None)).create() == f"data:image/jpeg;base64,{JPEG}"


@pytest.mark.parametrize(
    ("given", "message"),
    [
        ({"key": ""}, "Google API key"),
        ({"ratio": "2:1"}, "offered shapes"),
        ({"size": "8K"}, "offered shapes"),
        ({"prompt": " "}, "Describe the picture"),
        ({"prompt": "x" * 6001}, "Describe the picture"),
        ({"prompt": "my password is hunter22"}, "Remove passwords"),
        ({"reference": "https://example.com/a.png"}, "PNG picture"),
        ({"reference": f"data:image/jpeg;base64,{JPEG}"}, "PNG picture"),
        ({"reference": f"data:image/png;base64,{JPEG}"}, "PNG picture"),
        ({"reference": "data:image/png;base64,!!"}, "PNG picture"),
        ({"reference": "data:image/png;base64," + "A" * 12_000_000}, "PNG picture"),
    ],
)
def test_unsuitable_input_sends_nothing(given: dict[str, str], message: str) -> None:
    google = Google(_picture())
    with pytest.raises(ValueError, match=message):
        google.create(**given)
    assert google.requests == []


@pytest.mark.parametrize(
    ("reply", "status", "message"),
    [
        ({"promptFeedback": {"blockReason": "SAFETY"}}, 200, "declined"),
        ({"candidates": []}, 200, "no picture"),
        ({"candidates": [{"content": {"parts": [{"text": "no"}]}}]}, 200, "no picture"),
        ({"candidates": [{"finishReason": "SAFETY"}]}, 200, "no picture"),
        ([], 200, "no picture"),
        (_picture(PNG, "image/svg+xml"), 200, "cannot show"),
        (_picture(PNG, "image/jpeg"), 200, "cannot show"),
        (_picture('x" onerror="'), 200, "cannot show"),
        ({"error": {"details": [{"reason": "API_KEY_INVALID"}]}}, 400, "rejected the API key"),
        ({"error": {"message": "private g-key"}}, 400, "error 400"),
        ({}, 429, "rate limit"),
        ({}, 503, "busy"),
    ],
)
def test_problems_are_explained_without_a_second_paid_request(
    reply: object, status: int, message: str
) -> None:
    google = Google(reply, status)
    with pytest.raises(LLMError, match=message) as error:
        google.create()
    assert "g-key" not in str(error.value) and len(google.requests) == 1


def test_it_can_be_stopped() -> None:
    release = threading.Event()

    def handle(_: httpx2.Request) -> httpx2.Response:
        release.wait(5)
        return httpx2.Response(500)

    try:
        with pytest.raises(RequestCancelled):
            create_image(
                "k",
                "a lamp",
                "1:1",
                "1K",
                None,
                cancelled=lambda: True,
                transport=httpx2.MockTransport(handle),
            )
    finally:
        release.set()
