"""Claude through the official Anthropic SDK."""

import json
import os
from collections.abc import Callable, Sequence
from concurrent.futures import Future, wait
from threading import Thread

import anthropic
from anthropic.types import Message, MessageParam, ToolParam

from jarvis.brain.provider import LLMError, RequestCancelled, never_cancelled

_MAX_TOKENS = 8000
_TIMEOUT_S = 30.0
_UNREADABLE = "The Anthropic API sent an unreadable answer."


def _interruptible[T](call: Callable[[], T], cancelled: Callable[[], bool]) -> T:
    """Run a blocking call so that it can be stopped, as Windows cannot interrupt a socket read.

    An interrupted call finishes in the background and its result is dropped.
    """
    future: Future[T] = Future()

    def run() -> None:
        try:
            future.set_result(call())
        except BaseException as exc:
            future.set_exception(exc)

    Thread(target=run, daemon=True).start()
    while not wait([future], timeout=0.05).done:
        if cancelled():
            raise RequestCancelled
    return future.result()


def build_client(
    api_key: str, http_client: anthropic.DefaultHttpxClient | None = None
) -> anthropic.Anthropic:
    # The SDK merges these over the explicit key and has no option to ignore them.
    os.environ.pop("ANTHROPIC_CUSTOM_HEADERS", None)
    return anthropic.Anthropic(
        # Explicit, so a key or API address meant for other tools is never picked up.
        api_key=api_key,
        base_url="https://api.anthropic.com",
        timeout=_TIMEOUT_S,
        # The SDK honours any retry-after delay, which could stall the assistant indefinitely.
        max_retries=0,
        http_client=http_client,
    )


class AnthropicProvider:
    def __init__(
        self,
        client: anthropic.Anthropic,
        model: str,
        cancelled: Callable[[], bool] = never_cancelled,
    ) -> None:
        self._client = client
        self._model = model
        self._cancelled = cancelled

    def complete(
        self, *, system: str, messages: Sequence[MessageParam], tools: Sequence[ToolParam]
    ) -> Message:
        try:
            message = _interruptible(
                lambda: self._client.messages.create(
                    model=self._model,
                    max_tokens=_MAX_TOKENS,
                    system=system,
                    messages=messages,
                    tools=tools,
                    tool_choice={"type": "auto", "disable_parallel_tool_use": True},
                    output_config={"effort": "low"},
                ),
                self._cancelled,
            )
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise LLMError(_UNREADABLE) from exc
        except anthropic.AuthenticationError as exc:
            raise LLMError("The Anthropic API key was rejected.") from exc
        except anthropic.PermissionDeniedError as exc:
            raise LLMError("The Anthropic API key does not have access to this.") from exc
        except anthropic.NotFoundError as exc:
            raise LLMError(f"The model {self._model} was not found.") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("The Anthropic API rate limit was reached. Try again later.") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(
                f"The Anthropic API returned error {exc.status_code} (request {exc.request_id})."
            ) from exc
        except anthropic.APITimeoutError as exc:
            raise LLMError("The Anthropic API took too long to answer.") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("Could not reach the Anthropic API. Check the connection.") from exc
        except anthropic.AnthropicError as exc:
            raise LLMError(f"The Anthropic SDK failed: {type(exc).__name__}.") from exc
        # The SDK does not validate, so a broken proxy can yield a string or missing fields.
        fields: list[object] = [getattr(message, name, None) for name in ("usage", "content")]
        if None in fields:
            raise LLMError(_UNREADABLE)
        return message
