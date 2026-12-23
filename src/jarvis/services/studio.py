"""Pictures from Google's image model. Every one is paid with the user's own key."""

import base64
import binascii
from collections.abc import Callable

import httpx2

from jarvis.brain.interrupt import interruptible
from jarvis.brain.provider import LLMError, never_cancelled
from jarvis.safety.audit import contains_secret
from jarvis.safety.policy import Refusal
from jarvis.services.http import request_json

_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/gemini-nano-banana-3:generateContent"
)
RATIOS = frozenset({"16:9", "9:16", "1:1", "4:5"})
SIZES = frozenset({"1K", "4K"})
MAX_PROMPT = 6_000
MAX_REFERENCE = 12_000_000
_MAX_REPLY = 32 * 1024 * 1024
_PNG = "data:image/png;base64,"
_STARTS = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff", "image/webp": b"RIFF"}


def _is_image(data: str, kind: str) -> bool:
    try:
        return base64.b64decode(data, validate=True).startswith(_STARTS[kind])
    except (binascii.Error, ValueError):
        return False


def create_image(
    key: str,
    prompt: str,
    ratio: str,
    size: str,
    reference: str | None,
    *,
    cancelled: Callable[[], bool] = never_cancelled,
    transport: httpx2.BaseTransport | None = None,
) -> str:
    """Return the picture as a data URL.

    Raises Refusal, which is a ValueError, if the input is unsuitable, or LLMError or
    RequestCancelled. A cancelled request may still be charged.
    """
    if not key:
        raise Refusal("Add a Google API key in the settings first.")
    if ratio not in RATIOS or size not in SIZES:
        raise Refusal("Choose one of the offered shapes and sizes.")
    if not prompt.strip() or len(prompt) > MAX_PROMPT:
        raise Refusal("Describe the picture in at most 6,000 characters.")
    if contains_secret(prompt):
        raise Refusal("Remove passwords and keys from the description.")
    parts: list[dict[str, object]] = []
    if reference is not None:
        data = reference.removeprefix(_PNG)
        if len(reference) > MAX_REFERENCE or data == reference or not _is_image(data, "image/png"):
            raise Refusal("Choose a PNG picture under 9 MB as the reference.")
        parts.append({"inlineData": {"mimeType": "image/png", "data": data}})
    parts.append({"text": prompt.encode("utf-8", "replace").decode()})
    body = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "responseModalities": ["IMAGE"],
            "imageConfig": {"aspectRatio": ratio, "imageSize": size},
        },
    }
    client = httpx2.Client(
        headers={"x-goog-api-key": key},
        timeout=httpx2.Timeout(150, connect=10),
        follow_redirects=False,
        transport=transport,
    )
    try:
        reply = interruptible(
            lambda: request_json(
                client, "POST", _URL, service="Google", body=body, max_reply=_MAX_REPLY
            ),
            cancelled,
        )
    finally:
        client.close()
    return _picture(reply)


def _picture(reply: object) -> str:
    if isinstance(reply, dict) and (reply.get("promptFeedback") or {}).get("blockReason"):
        raise LLMError("Google declined this description.")
    try:
        parts = reply["candidates"][0]["content"]["parts"]  # type: ignore[index]
        picture = next(part["inlineData"] for part in parts if "inlineData" in part)
        kind, data = picture.get("mimeType", "image/jpeg"), picture["data"]
    except (KeyError, IndexError, TypeError, AttributeError, StopIteration) as exc:
        raise LLMError("Google returned no picture. Try another description.") from exc
    if kind not in _STARTS or not isinstance(data, str) or not _is_image(data, kind):
        raise LLMError("Google returned a picture that Jarvis cannot show.")
    return f"data:{kind};base64,{data}"
