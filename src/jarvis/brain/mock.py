"""Stand-ins for a real model: scripted for tests, rule-based for offline demos."""

from collections.abc import Iterable, Sequence
from uuid import uuid4

from anthropic.types import (
    Message,
    MessageParam,
    StopReason,
    TextBlock,
    ToolParam,
    ToolUseBlock,
    Usage,
)


def make_reply(
    text: str = "",
    *calls: tuple[str, object],
    stop: StopReason | None = None,
    input_tokens: int = 0,
) -> Message:
    content: list[TextBlock | ToolUseBlock] = [TextBlock(type="text", text=text)] if text else []
    for name, args in calls:
        # model_construct lets tests pass the malformed arguments a real model could produce.
        content.append(
            ToolUseBlock.model_construct(
                type="tool_use", id=f"toolu_{uuid4().hex}", name=name, input=args
            )
        )
    return Message.model_construct(
        id=f"msg_{uuid4().hex}",
        type="message",
        role="assistant",
        model="mock",
        content=content,
        stop_reason=stop or ("tool_use" if calls else "end_turn"),
        stop_sequence=None,
        usage=Usage(input_tokens=input_tokens, output_tokens=0),
    )


class MockLLM:
    """Plays back scripted replies and records the messages of every request."""

    def __init__(self, replies: Iterable[Message | BaseException]) -> None:
        self._replies = iter(replies)
        self.requests: list[list[MessageParam]] = []
        self.tools: list[ToolParam] = []

    def complete(
        self, *, system: str, messages: Sequence[MessageParam], tools: Sequence[ToolParam]
    ) -> Message:
        self.requests.append(list(messages))
        self.tools = list(tools)
        reply = next(self._replies)
        if isinstance(reply, BaseException):
            raise reply
        return reply


class DemoLLM:
    """Keyword matching for `jarvis chat --mock`, so the app runs without an API key."""

    def complete(
        self, *, system: str, messages: Sequence[MessageParam], tools: Sequence[ToolParam]
    ) -> Message:
        content = messages[-1]["content"]
        if not isinstance(content, str):
            results = [
                str(block["content"])
                for block in content
                if isinstance(block, dict) and block["type"] == "tool_result"
            ]
            return make_reply(" ".join(results))
        words = content.lower().rstrip("?.! ").split()
        if "time" in words:
            return make_reply("", ("get_time", {}))
        if "status" in words:
            return make_reply("", ("get_system_status", {}))
        if words and words[0] == "open":
            return make_reply("", ("open_app", {"name": " ".join(words[1:])}))
        return make_reply('Demo mode understands "time", "status" and "open <app>".')
