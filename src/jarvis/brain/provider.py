"""The interface between the router and a language model."""

from collections.abc import Sequence
from typing import Protocol

from anthropic.types import Message, MessageParam, ToolParam


class LLMError(Exception):
    """The model could not answer. The message is safe to show to the user."""


class RequestCancelled(Exception):
    """The user stopped the request."""


def never_cancelled() -> bool:
    return False


class LLMProvider(Protocol):
    def complete(
        self, *, system: str, messages: Sequence[MessageParam], tools: Sequence[ToolParam]
    ) -> Message:
        """Return one model response, or raise LLMError or RequestCancelled."""
