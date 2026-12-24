"""The interface between the router and a language model."""

import re
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Protocol

from anthropic.types import Message, MessageParam, ToolParam


class LLMError(Exception):
    """The model could not answer. The message is safe to show to the user."""


class ModelMissing(LLMError):
    """The model is not installed on this PC."""


class RequestCancelled(Exception):
    """The user stopped the request."""


def never_cancelled() -> bool:
    return False


_ABOUT_TIME = re.compile(
    r"\b(?:times?|clock|dates?|days?|to(?:day|night|morrow)|yesterday|now|hours?|minutes?|when|ago"
    r"|late|early|morning|noon|afternoon|evening|night|weeks?|weekend|months?|years?|until"
    r"|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b",
    re.I,
)


def time_note(request: str, now: datetime) -> str:
    """Small models repeat an old time from the conversation instead of asking for the new one, and
    repeat this one to anybody, so only a request that could be about time gets it."""
    if not _ABOUT_TIME.search(request):
        return ""
    return f"\n\n(It is now {now:%A} {now.day} {now:%B %Y}, {now:%H:%M}.)"


def picture_data(block: object) -> str:
    """Return the base64 text of a picture in a message."""
    data: str = field_of(field_of(block, "source"), "data")
    return data


def field_of(block: object, name: str) -> Any:
    return block.get(name) if isinstance(block, dict) else getattr(block, name, None)


class LLMProvider(Protocol):
    def complete(
        self, *, system: str, messages: Sequence[MessageParam], tools: Sequence[ToolParam]
    ) -> Message:
        """Return one model response, or raise LLMError or RequestCancelled."""
