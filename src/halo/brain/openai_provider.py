"""Any model with the Chat Completions API: OpenAI, an online service or a server on this PC."""

import json
import re
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

import httpx2
from anthropic.types import (
    Message,
    MessageParam,
    StopReason,
    TextBlock,
    ToolParam,
    ToolUseBlock,
    Usage,
)
from pydantic import BaseModel, Field, ValidationError

from halo.brain.interrupt import interruptible
from halo.brain.provider import (
    LLMError,
    RequestCancelled,
    field_of,
    never_cancelled,
    picture_data,
    time_note,
)
from halo.config import is_cloud_name
from halo.services.http import StatusError, request_text

OPENAI_URL = "https://api.openai.com/v1"
Kind = Literal["openai", "compatible", "local"]
NAMES: dict[Kind, str] = {
    "openai": "OpenAI",
    "compatible": "The online model service",
    "local": "The model server on this PC",
}
_LOCAL_ANSWER_TOKENS = 1_500
_ANSWER_TOKENS = 8_000
_LOCAL_MAX_RESULT = 5_000
# Loading a model from a slow disk can take minutes.
_LOCAL_TIMEOUT = httpx2.Timeout(180, connect=3)
_TIMEOUT = httpx2.Timeout(90, connect=10)
_CHECK_TIMEOUT = httpx2.Timeout(12, connect=3)
_THOUGHTS = re.compile(r"\s*<think>.*?</think>", re.S)


class _Function(BaseModel):
    name: str
    arguments: Any = None


class _Call(BaseModel):
    function: _Function


class _Reply(BaseModel):
    content: str | None = None
    refusal: str | None = None
    tool_calls: list[_Call] | None = None


class _Choice(BaseModel):
    message: _Reply
    finish_reason: str | None = None


class _Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0


class _Completion(BaseModel):
    choices: list[_Choice] = Field(min_length=1)
    usage: _Usage | None = None


class _Failure(BaseModel):
    """Some services report an error with the status of a success."""

    error: Any = None


class _Remote(BaseModel):
    """What Ollama says about a model that it passes on to its own servers."""

    remote_model: str | None = None
    remote_host: str | None = None


def connect(
    base_url: str, key: str | None, *, local: bool, transport: httpx2.BaseTransport | None = None
) -> httpx2.Client:
    """Return a client that sends the key to `base_url` only."""
    return httpx2.Client(
        base_url=base_url,
        headers={"Authorization": f"Bearer {key}"} if key else {},
        timeout=_LOCAL_TIMEOUT if local else _TIMEOUT,
        # A proxy could carry a local request off this PC.
        trust_env=not local,
        follow_redirects=False,
        transport=transport,
    )


def _convert(
    system: str, messages: Sequence[MessageParam], now: datetime, max_result: int | None
) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for message in messages:
        content = message["content"]
        if isinstance(content, str):
            converted.append({"role": message["role"], "content": content})
            continue
        text, calls, pictures = "", [], []
        for block in content:
            kind = field_of(block, "type")
            if kind == "text":
                text += field_of(block, "text")
            elif kind == "image":
                url = f"data:image/png;base64,{picture_data(block)}"
                pictures.append({"type": "image_url", "image_url": {"url": url}})
            elif kind == "tool_use":
                arguments = json.dumps(field_of(block, "input"))
                function = {"name": field_of(block, "name"), "arguments": arguments}
                calls.append(
                    {"id": field_of(block, "id"), "type": "function", "function": function}
                )
            elif kind == "tool_result":
                result = str(field_of(block, "content"))
                if max_result is not None and len(result) > max_result:
                    result = result[:max_result] + "\n[The rest was cut off.]"
                if field_of(block, "is_error"):
                    result = f"Failed: {result}"
                converted.append(
                    {
                        "role": "tool",
                        "tool_call_id": field_of(block, "tool_use_id"),
                        "content": result,
                    }
                )
        if calls:
            converted.append({"role": "assistant", "content": text or None, "tool_calls": calls})
        elif pictures:
            parts = [*pictures, {"type": "text", "text": text}]
            converted.append({"role": "user", "content": parts})
        elif text or message["role"] == "assistant":
            converted.append({"role": message["role"], "content": text})
    # As for Ollama, only the newest request carries the time.
    for message_out in reversed(converted):
        if message_out["role"] == "user" and isinstance(message_out["content"], str):
            message_out["content"] += time_note(message_out["content"], now)
            break
    return converted


def _arguments(raw: Any) -> dict[str, Any]:
    if raw is None or raw == "":
        return {}
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, RecursionError):
        value = None
    # No tool accepts this name, so the registry refuses the call and the model learns why.
    return value if isinstance(value, dict) else {"unreadable_arguments": True}


class OpenAIProvider:
    """Sends every request once, as a repeated one could be paid twice."""

    def __init__(
        self,
        kind: Kind,
        base_url: str,
        model: str,
        key: str | None = None,
        *,
        cancelled: Callable[[], bool] = never_cancelled,
        transport: httpx2.BaseTransport | None = None,
        now: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._kind = kind
        self._local = kind == "local"
        self._name = NAMES[kind]
        self._base_url = base_url
        self._model = model
        self._key = key
        self._cancelled = cancelled
        self._transport = transport
        self._now = now
        self._checked = False

    def _connect(self, key: str | None) -> httpx2.Client:
        return connect(self._base_url, key, local=self._local, transport=self._transport)

    def complete(
        self, *, system: str, messages: Sequence[MessageParam], tools: Sequence[ToolParam]
    ) -> Message:
        # Converted here, because the history may change once an interrupted request is dropped.
        body = self._body(system, messages, tools)
        client = self._connect(self._key)
        try:
            return interruptible(lambda: self._send(client, body), self._cancelled)
        finally:
            # A server stops working on an answer once the connection closes.
            client.close()

    def _body(
        self, system: str, messages: Sequence[MessageParam], tools: Sequence[ToolParam]
    ) -> dict[str, Any]:
        converted = _convert(
            system, messages, self._now(), _LOCAL_MAX_RESULT if self._local else None
        )
        body: dict[str, Any] = {"model": self._model, "messages": converted, "stream": False}
        if self._kind == "openai":
            body |= {"max_completion_tokens": _ANSWER_TOKENS, "store": False}
        else:
            body["max_tokens"] = _LOCAL_ANSWER_TOKENS if self._local else _ANSWER_TOKENS
        if self._local:
            body["temperature"] = 0.2
            if "qwen3" in self._model.lower():
                # Its thoughts would use up the room for the answer.
                converted[0]["content"] += "\n/no_think"
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool["name"],
                        "description": tool.get("description", ""),
                        "parameters": tool["input_schema"],
                    },
                }
                for tool in tools
            ]
            if self._kind == "openai":
                body["parallel_tool_calls"] = False
        return body

    def _check_local(self) -> None:
        """Refuse a model that Ollama would run on its own servers. Other servers do not answer."""
        if self._checked:
            return
        elsewhere = LLMError(
            f"The model {self._model} does not run on this PC. Choose another one."
        )
        if is_cloud_name(self._model):
            raise elsewhere
        with self._connect(None) as client:
            client.timeout = _CHECK_TIMEOUT
            try:
                data = request_text(
                    client,
                    "POST",
                    str(httpx2.URL(self._base_url).copy_with(path="/api/show")),
                    service=self._name,
                    body={"model": self._model},
                )
                info = _Remote.model_validate_json(data)
            except (StatusError, ValidationError):
                info = _Remote()
        if info.remote_model or info.remote_host:
            raise elsewhere
        self._checked = True

    def _send(self, client: httpx2.Client, body: dict[str, Any]) -> Message:
        if self._local:
            self._check_local()
            if self._cancelled():
                raise RequestCancelled
        try:
            data = request_text(client, "POST", "chat/completions", service=self._name, body=body)
        except StatusError as exc:
            if exc.status == 404:
                raise LLMError(f"{self._name} does not have the model {self._model}.") from exc
            raise
        try:
            if _Failure.model_validate_json(data).error:
                raise LLMError(f"{self._name} returned an error instead of an answer.")
            completion = _Completion.model_validate_json(data)
        except ValidationError as exc:
            raise LLMError(f"{self._name} sent an unreadable answer.") from exc
        return self._message(completion, body)

    def _message(self, completion: _Completion, body: dict[str, Any]) -> Message:
        choice = completion.choices[0]
        reply = choice.message
        text = _THOUGHTS.sub("", reply.content or "", count=1)
        content: list[TextBlock | ToolUseBlock] = []
        if text:
            content.append(TextBlock(type="text", text=text))
        for call in reply.tool_calls or []:
            # Not validated here, because the registry checks the arguments of every call. The
            # server's own id is left out, as some servers repeat it.
            content.append(
                ToolUseBlock.model_construct(
                    type="tool_use",
                    id=f"toolu_{uuid4().hex}",
                    name=call.function.name,
                    input=_arguments(call.function.arguments),
                )
            )
        usage = completion.usage or _Usage(
            # About 4 characters each, or a long conversation would never be noticed.
            prompt_tokens=len(json.dumps(body)) // 4,
            completion_tokens=len(text) // 4,
        )
        return Message.model_construct(
            id=f"msg_{uuid4().hex}",
            type="message",
            role="assistant",
            model=self._model,
            content=content,
            stop_reason=_stop_reason(choice),
            stop_sequence=None,
            usage=Usage(input_tokens=usage.prompt_tokens, output_tokens=usage.completion_tokens),
        )


def _stop_reason(choice: _Choice) -> StopReason:
    reason = choice.finish_reason
    if choice.message.refusal or reason == "content_filter":
        return "refusal"
    if choice.message.tool_calls:
        # Without one of these the calls may be incomplete, so none of them runs.
        return "tool_use" if reason in {"tool_calls", "function_call", "stop"} else "max_tokens"
    finished = {None, "stop", "end_turn", "eos", "eos_token", "tool_calls", "function_call"}
    return "end_turn" if reason in finished else "max_tokens"
