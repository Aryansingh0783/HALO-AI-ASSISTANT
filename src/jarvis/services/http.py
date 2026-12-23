"""One bounded JSON request, with errors that are safe to show."""

import json
from typing import Any

import httpx2

from jarvis.brain.provider import LLMError

MAX_REPLY = 4_000_000


class StatusError(LLMError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _explain(status: int, service: str) -> str:
    if 300 <= status < 400:
        return f"{service} answered from another address, which Jarvis does not follow."
    if status >= 500:
        return f"{service} is busy or unavailable (error {status}). Try again later."
    return {
        401: f"{service} rejected the API key.",
        402: f"{service} reports that there is no credit left.",
        403: f"{service} does not allow this with the API key.",
        404: f"{service} did not find this. Check the address and the model.",
        408: f"{service} took too long to answer.",
        413: f"{service} says that the request is too long.",
        429: f"The rate limit of {service} was reached. Try again later.",
    }.get(status, f"{service} returned error {status}.")


def request_text(
    client: httpx2.Client,
    method: str,
    url: str,
    *,
    service: str,
    body: object = None,
    max_reply: int = MAX_REPLY,
) -> bytes:
    """Send one request, never a second one. Raises LLMError without quoting the answer."""
    try:
        with client.stream(method, url, json=body) as response:
            if response.status_code != 200:
                raise StatusError(response.status_code, _status(response, service))
            data = bytearray()
            for part in response.iter_bytes():
                data += part
                if len(data) > max_reply:
                    raise LLMError(f"The answer from {service} is too large.")
            return bytes(data)
    except (httpx2.ConnectError, httpx2.ConnectTimeout) as exc:
        raise LLMError(f"Could not reach {service}. Check that it is available.") from exc
    except httpx2.TimeoutException as exc:
        raise LLMError(f"{service} took too long to answer.") from exc
    except httpx2.HTTPError as exc:
        raise LLMError(f"The connection to {service} was lost.") from exc


def _status(response: httpx2.Response, service: str) -> str:
    status = response.status_code
    if status == 400:
        # Google reports a wrong key this way. Nothing else from the answer is used.
        start = b""
        for part in response.iter_bytes():
            start += part
            if len(start) > 16_384:
                break
        if b"API_KEY_INVALID" in start:
            status = 401
    return _explain(status, service)


def request_json(
    client: httpx2.Client,
    method: str,
    url: str,
    *,
    service: str,
    body: object = None,
    max_reply: int = MAX_REPLY,
) -> Any:
    data = request_text(client, method, url, service=service, body=body, max_reply=max_reply)
    try:
        # NaN is not JSON, and half an emoji cannot be saved or sent.
        value = json.loads(data, parse_constant=lambda _: None)
        return json.loads(json.dumps(value, ensure_ascii=False).encode("utf-8", "replace"))
    except (ValueError, RecursionError) as exc:
        raise LLMError(f"{service} sent an unreadable answer.") from exc
