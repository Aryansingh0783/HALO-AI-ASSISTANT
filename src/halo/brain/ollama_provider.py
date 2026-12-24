"""A model on this PC, through Ollama."""

import contextlib
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from threading import Event, Thread
from typing import Any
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
from pydantic import BaseModel, ValidationError

from halo.brain.interrupt import interruptible
from halo.brain.provider import (
    LLMError,
    ModelMissing,
    RequestCancelled,
    field_of,
    never_cancelled,
    picture_data,
    time_note,
)
from halo.config import is_cloud_name

# Fixed, because requests and clipboard text must not go to another PC by a wrong setting.
_ADDRESS = "http://127.0.0.1:11434"
# Set explicitly, because Ollama silently drops the oldest text when its own default is too small.
_CONTEXT_TOKENS = 16_384
_ANSWER_TOKENS = 1_500
# A new conversation starts above this, which leaves room for one more turn with tool results.
MAX_CONVERSATION_TOKENS = 9_000
_MAX_RESULT = 5_000
# Loading a model from a slow disk can take minutes.
# Windows takes 2 s to report that nothing listens at an address, which this cuts short.
_TIMEOUT = httpx2.Timeout(180, connect=0.5)
_RETRY_S = 3.0
_UNREADABLE = "Ollama sent an unreadable answer."


class _Model(BaseModel):
    """What Ollama says about an installed model."""

    capabilities: list[str] = []
    remote_model: str | None = None
    remote_host: str | None = None


class _Function(BaseModel):
    name: str
    arguments: Any = None


class _Call(BaseModel):
    function: _Function


class _Reply(BaseModel):
    content: str = ""
    tool_calls: list[_Call] | None = None


class _Chunk(BaseModel):
    """One line of a streamed answer."""

    message: _Reply = _Reply()
    done: bool = False
    done_reason: str | None = None
    prompt_eval_count: int = 0
    eval_count: int = 0
    error: str | None = None


def _to_ollama(
    system: str, messages: Sequence[MessageParam], now: datetime
) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = [{"role": "system", "content": system}]
    tool_names: dict[str, str] = {}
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
                pictures.append(picture_data(block))
            elif kind == "tool_use":
                name = field_of(block, "name")
                tool_names[field_of(block, "id")] = name
                calls.append({"function": {"name": name, "arguments": field_of(block, "input")}})
            elif kind == "tool_result":
                result = str(field_of(block, "content"))
                if len(result) > _MAX_RESULT:
                    result = result[:_MAX_RESULT] + "\n[The rest was cut off.]"
                if field_of(block, "is_error"):
                    result = f"Failed: {result}"
                name = tool_names.get(field_of(block, "tool_use_id"), "")
                converted.append({"role": "tool", "tool_name": name, "content": result})
        if message["role"] == "assistant":
            turn: dict[str, Any] = {"role": "assistant", "content": text}
            converted.append({**turn, "tool_calls": calls} if calls else turn)
        elif pictures:
            converted.append({"role": "user", "content": text, "images": pictures})
    # Small models repeat an old time from the conversation instead of asking for the new one.
    # Only the newest request carries it, so that Ollama can reuse the work on everything before.
    for message_out in reversed(converted):
        if message_out["role"] == "user":
            message_out["content"] += time_note(message_out["content"], now)
            break
    return converted


def _tools_to_ollama(tools: Sequence[ToolParam]) -> list[dict[str, Any]]:
    return [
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


class OllamaProvider:
    def __init__(
        self,
        model: str,
        *,
        keep_loaded_minutes: int = 60,
        cancelled: Callable[[], bool] = never_cancelled,
        transport: httpx2.BaseTransport | None = None,
        now: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._model = model
        self._keep_alive = f"{keep_loaded_minutes}m"
        self._cancelled = cancelled
        self._now = now
        self._transport = transport
        self._client = self._connect()
        self._info: _Model | None = None
        self._closed = Event()

    def _connect(self) -> httpx2.Client:
        # A proxy or a redirect could carry the request off this PC.
        return httpx2.Client(
            base_url=_ADDRESS,
            timeout=_TIMEOUT,
            trust_env=False,
            follow_redirects=False,
            transport=self._transport,
        )

    def complete(
        self, *, system: str, messages: Sequence[MessageParam], tools: Sequence[ToolParam]
    ) -> Message:
        # Converted here, because the history may change once an interrupted request is dropped.
        body = {
            "messages": _to_ollama(system, messages, self._now()),
            "tools": _tools_to_ollama(tools),
        }
        stopped = Event()
        client = self._connect()
        try:
            return interruptible(lambda: self._chat(client, body, stopped), self._cancelled)
        finally:
            # Ollama stops working on an answer once its connection closes, even before it
            # has sent anything.
            stopped.set()
            client.close()

    def preload(self, system: str, tools: Sequence[ToolParam]) -> None:
        """Load the model in the background, as soon as Ollama runs, and let it read what every
        request starts with. Another problem is reported by the first request."""
        body = {
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": "Hi"}],
            "tools": _tools_to_ollama(tools),
            "stream": False,
        }

        def load() -> None:
            # Also covers a client that `close` closed meanwhile.
            with contextlib.suppress(LLMError, RuntimeError):
                while not self._is_running():
                    if self._closed.wait(_RETRY_S):
                        return
                if "thinking" in self._check_for(tools).capabilities:
                    body["think"] = False
                request = self._request(body)
                request["options"] = {**request["options"], "num_predict": 1}
                self._post("/api/chat", request)

        Thread(target=load, name="load model", daemon=True).start()

    def _is_running(self) -> bool:
        try:
            self._client.get("/api/version")
        except httpx2.HTTPError:
            return False
        return True

    def close(self) -> None:
        """Free the graphics memory, if Ollama is running and the model was used."""
        self._closed.set()
        if self._info is not None:
            with contextlib.suppress(httpx2.HTTPError):
                self._client.post(
                    "/api/generate", json={"model": self._model, "keep_alive": 0}, timeout=2
                )
        self._client.close()

    def _request(self, body: dict[str, Any]) -> dict[str, Any]:
        return {
            "model": self._model,
            "keep_alive": self._keep_alive,
            # The same for every request, because Ollama loads the model again when it changes.
            "options": {
                "num_ctx": _CONTEXT_TOKENS,
                "num_predict": _ANSWER_TOKENS,
                "temperature": 0.2,
            },
            **body,
        }

    def _check(self) -> _Model:
        if self._info is not None:
            return self._info
        if is_cloud_name(self._model):
            raise LLMError(self._runs_elsewhere())
        try:
            info = _Model.model_validate_json(self._post("/api/show", {"model": self._model}))
        except ValidationError as exc:
            raise LLMError(_UNREADABLE) from exc
        # A renamed cloud model no longer shows it in its name.
        if info.remote_model or info.remote_host:
            raise LLMError(self._runs_elsewhere())
        self._info = info
        return info

    def _check_for(self, tools: object) -> _Model:
        info = self._check()
        if tools and "tools" not in info.capabilities:
            raise LLMError(f"The model {self._model} cannot use tools. Choose another one.")
        return info

    def can_see(self) -> bool:
        """Whether the model understands pictures. Raises LLMError or RequestCancelled."""
        return "vision" in interruptible(self._check, self._cancelled).capabilities

    def _runs_elsewhere(self) -> str:
        return f"The model {self._model} does not run on this PC. Choose another one."

    def _post(self, path: str, body: dict[str, Any]) -> bytes:
        with self._errors():
            response = self._client.post(path, json=body)
            self._raise_for_status(response)
            return response.content

    def _raise_for_status(self, response: httpx2.Response) -> None:
        if response.status_code == 404:
            raise ModelMissing(
                f"The model {self._model} is not installed. "
                f"Install it with: ollama pull {self._model}"
            )
        if response.status_code != 200:
            raise LLMError(f"Ollama returned error {response.status_code}.")

    @contextlib.contextmanager
    def _errors(self) -> Iterator[None]:
        try:
            yield
        except (httpx2.ConnectError, httpx2.ConnectTimeout) as exc:
            raise LLMError("Ollama is not running. Start it, or choose another AI.") from exc
        except httpx2.TimeoutException as exc:
            raise LLMError("The model on this PC took too long to answer.") from exc
        except httpx2.HTTPError as exc:
            raise LLMError("The connection to Ollama was lost.") from exc

    def _chat(self, client: httpx2.Client, body: dict[str, Any], stopped: Event) -> Message:
        body = self._request({**body, "stream": True})
        # Models without this capability reject the field.
        if "thinking" in self._check_for(body["tools"]).capabilities:
            body["think"] = False
        if stopped.is_set():
            raise RequestCancelled
        text = ""
        calls: list[_Call] = []
        with self._errors(), client.stream("POST", "/api/chat", json=body) as response:
            self._raise_for_status(response)
            for line in response.iter_lines():
                if stopped.is_set():
                    break
                if not line.strip():
                    continue
                try:
                    chunk = _Chunk.model_validate_json(line)
                except ValidationError as exc:
                    raise LLMError(_UNREADABLE) from exc
                if chunk.error is not None:
                    raise LLMError("The model on this PC failed. Its log may say why.")
                text += chunk.message.content
                calls += chunk.message.tool_calls or []
                if chunk.done:
                    return self._message(text, calls, chunk)
        raise LLMError("The answer from Ollama was cut off.")

    def _message(self, text: str, calls: list[_Call], last: _Chunk) -> Message:
        content: list[TextBlock | ToolUseBlock] = []
        if text:
            content.append(TextBlock(type="text", text=text))
        for call in calls:
            # Not validated here, because the registry checks the arguments of every call.
            content.append(
                ToolUseBlock.model_construct(
                    type="tool_use",
                    id=f"toolu_{uuid4().hex}",
                    name=call.function.name,
                    input=call.function.arguments or {},
                )
            )
        stop: StopReason = "tool_use" if calls else "end_turn"
        # The last call may be incomplete, so none of them runs.
        if last.done_reason == "length":
            stop = "max_tokens"
        return Message.model_construct(
            id=f"msg_{uuid4().hex}",
            type="message",
            role="assistant",
            model=self._model,
            content=content,
            stop_reason=stop,
            stop_sequence=None,
            usage=Usage(input_tokens=last.prompt_eval_count, output_tokens=last.eval_count),
        )
