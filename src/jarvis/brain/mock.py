"""Stand-ins for a real model: scripted for tests, rule-based for offline demos."""

import re
from collections.abc import Callable, Iterable, Sequence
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


_DEMO_HELP = (
    'Demo mode understands "time", "status", "open notepad", "open example.com", '
    '"type hello into notepad", "close notepad", "volume", "volume 30", "mute", "unmute", '
    '"play", "pause", "next", "previous", "screenshot", "windows", "focus <window>", '
    '"minimize <window>", "lock", "sleep", "clipboard", "copy <text>", "find <file>", '
    '"open file <name>", "create file <name>" and "rename <file> to <name>".'
)
_DEMO_CALLS: list[tuple[str, str, Callable[[re.Match[str]], dict[str, object]]]] = [
    # The first pattern that matches the whole request wins.
    (r"type (.+) in ?to (.+)", "type_text", lambda m: {"text": m[1], "window": m[2]}),
    (r"type (.+)", "type_text", lambda m: {"text": m[1], "window": "notepad"}),
    (r"copy (.+)", "write_clipboard", lambda m: {"text": m[1]}),
    (r"open file (.+)", "open_file", lambda m: {"path": m[1]}),
    (r"open (\S+)\.exe", "open_app", lambda m: {"name": m[1]}),
    (
        r"open (.+\.(?:txt|md|csv|pdf|docx|xlsx|png|jpg|mp3|mp4))",
        "open_file",
        lambda m: {"path": m[1]},
    ),
    (r"open (https?://\S+)", "open_url", lambda m: {"url": m[1]}),
    (r"open (\S+\.\S+)", "open_url", lambda m: {"url": f"https://{m[1]}"}),
    (r"open (\S+) dot (\S+)", "open_url", lambda m: {"url": f"https://{m[1]}.{m[2]}"}),
    (r"open (.*)", "open_app", lambda m: {"name": m[1]}),
    (r"close (.+)", "close_app", lambda m: {"window": m[1]}),
    (r"focus (.+)", "focus_window", lambda m: {"window": m[1]}),
    (r"minimi[sz]e (.+)", "minimize_window", lambda m: {"window": m[1]}),
    (r"find (.+)", "search_files", lambda m: {"name": m[1]}),
    (r"create file (.+)", "create_file", lambda m: {"path": m[1]}),
    (r"rename (.+) to (.+)", "rename_file", lambda m: {"path": m[1], "new_name": m[2]}),
    (
        r"(?:set )?(?:the )?volume (?:to )?(\d+)(?:%| percent)?",
        "set_volume",
        lambda m: {"percent": int(m[1])},
    ),
    (r"unmute(?: .*)?", "set_mute", lambda m: {"muted": False}),
    (r"mute(?: .*)?", "set_mute", lambda m: {"muted": True}),
    (r"lock(?: .*)?", "lock_pc", lambda m: {}),
    (r".*\bvolume\b.*", "get_volume", lambda m: {}),
    (r".*\bscreenshot\b.*", "take_screenshot", lambda m: {}),
    (r".*\bwindows\b.*", "list_windows", lambda m: {}),
    (r".*\bclipboard\b.*", "read_clipboard", lambda m: {}),
    (r"(?:play|pause)(?: .*)?", "press_media_key", lambda m: {"key": "play_pause"}),
    (r"(next|previous)(?: .*)?", "press_media_key", lambda m: {"key": m[1].lower()}),
    (r"(?:go to )?sleep", "sleep_pc", lambda m: {}),
    (r".*\btime\b.*", "get_time", lambda m: {}),
    (r".*\bstatus\b.*", "get_system_status", lambda m: {}),
]


class DemoLLM:
    """Pattern matching for `--mock`, so that the app runs without an API key."""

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
        request = content.strip().rstrip("?.! ")
        for pattern, tool, arguments in _DEMO_CALLS:
            if match := re.fullmatch(pattern, request, re.I):
                return make_reply("", (tool, arguments(match)))
        return make_reply(_DEMO_HELP)
