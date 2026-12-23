"""Common requests that need no model. They pass the same policy, approval and audit."""

import re
from collections.abc import Callable, Sequence

from jarvis.actions.apps import AppList
from jarvis.actions.registry import NO_RETRY, ActionRegistry, ActionResult
from jarvis.brain.provider import RequestCancelled, never_cancelled
from jarvis.brain.router import DoneCall, LLMRouter

_Call = tuple[str, dict[str, object]]
_VOLUME_STEP = 10
_PC = r"(?: (?:the |this |my )?(?:pc|computer|laptop))"
_VOLUME = r"(?:the )?(?:volume|sound)"
_MUSIC = r"(?: (?:the |this )?(?:music|song|track|video|playback))?"
_CALLS: list[tuple[str, Callable[[re.Match[str]], _Call]]] = [
    (
        rf"(?:(?:set|turn|change) )?{_VOLUME} (?:(?:up |down )?to )?(\d{{1,3}})(?: ?%| percent)?",
        lambda m: ("set_volume", {"percent": int(m[1])}),
    ),
    (
        rf"{_VOLUME}|(?:what is|what's|how loud is) {_VOLUME}(?: level)?",
        lambda _: ("get_volume", {}),
    ),
    (rf"mute(?: {_VOLUME}| the speakers?)?", lambda _: ("set_mute", {"muted": True})),
    (rf"unmute(?: {_VOLUME}| the speakers?)?", lambda _: ("set_mute", {"muted": False})),
    (rf"(?:play|pause|resume){_MUSIC}", lambda _: ("press_media_key", {"key": "play_pause"})),
    (
        r"(?:play (?:the )?)?next(?: (?:song|track|video))?"
        r"|skip(?: (?:this |the )?(?:song|track|video))?",
        lambda _: ("press_media_key", {"key": "next"}),
    ),
    (
        r"(?:play (?:the )?)?previous(?: (?:song|track|video))?",
        lambda _: ("press_media_key", {"key": "previous"}),
    ),
    (
        r"(?:system |pc |computer )?status|how is (?:my|the) (?:pc|computer|laptop)(?: doing)?",
        lambda _: ("get_system_status", {}),
    ),
    (rf"lock{_PC}?", lambda _: ("lock_pc", {})),
    (rf"put{_PC} to sleep", lambda _: ("sleep_pc", {})),
    (rf"(?:restart|reboot){_PC}", lambda _: ("restart_pc", {})),
    (
        rf"shut ?down{_PC}|shut{_PC} down|(?:turn|switch) off{_PC}|(?:turn|switch){_PC} off",
        lambda _: ("shut_down_pc", {}),
    ),
]
_NEW = re.compile(r"(?:start )?(?:a )?(?:new|fresh) (?:conversation|chat)|start over")
_TIME = re.compile(r"(?:what time is it|what(?: is|'s) the time|time)")
_DATE = re.compile(
    r"what(?: is|'s) (?:the date|today's date|the date today)|what day is (?:it|today)|date"
)
_LOUDER = re.compile(
    rf"(?:turn |bring )?{_VOLUME} (up|down)|turn it (up|down)|(?:turn|bring) (up|down) {_VOLUME}"
    r"|(louder|quieter)"
)
_POLITE_START = re.compile(r"(?:(?:hey |ok |okay )?jarvis|please|(?:can|could|would) you) ")
# People say the name of the model, and speech recognition gets names wrong, as in "Hey Quinn, open
# Notepad". The comma shows that it is a name. Words that would turn the request around are kept.
_OTHER_NAME = re.compile(
    r"^\s*(?:hey|hi|hello|ok|okay) (?!(?:no|not|never|stop|wait|cancel)\b)\w+, ", re.I
)
_POLITE_END = re.compile(r" (?:jarvis|please|now|right now|for me|sir)")


def _plain(text: str) -> str:
    """Drop what speech recognition and politeness add, but keep every word that has a meaning."""
    text = _OTHER_NAME.sub("", text)
    words = " ".join(re.sub(r"[.,!?]+(?=\s|$)", "", text.casefold().replace("’", "'")).split())
    while match := _POLITE_START.match(words):
        words = words[match.end() :]
    while (match := _POLITE_END.search(words)) and match.end() == len(words):
        words = words[: match.start()]
    return words


# Words that stand in the names of apps but rarely mean one.
_VAGUE = {
    # fmt: off
    "the",
    "my",
    "a",
    "an",
    "it",
    "this",
    "that",
    "file",
    "code",
    "editor",
    "map",
    "google",
    "call",
    "chat",
    "page",
    "window",
    "game",
    "app",
    "music",
    "video",
    "picture",
    "project",
    "command",
    "system",
    "drive",
    "tools",
    "link",
    "website",
    "folder",
    "document",
    "report",
    # fmt: on
}


class Assistant:
    """Answers fixed commands at once, and passes everything else to the model."""

    def __init__(
        self,
        router: LLMRouter,
        registry: ActionRegistry,
        apps: AppList | None = None,
        on_close: Callable[[], None] = lambda: None,
        cancelled: Callable[[], bool] = never_cancelled,
        on_new_chat: Callable[[], None] = lambda: None,
    ) -> None:
        self._router = router
        self._registry = registry
        self._apps = apps
        self._on_close = on_close
        self._cancelled = cancelled
        # Called on the thread that asks.
        self.on_new_chat = on_new_chat
        self._chat: Sequence[tuple[str, str]] | None = None
        self._done: list[DoneCall] = []
        # Whether the last answer came from the model.
        self.asked_model = False

    def open_chat(self, turns: Sequence[tuple[str, str]]) -> None:
        """Continue this chat from the next request on. May be called from any thread."""
        self._chat = turns

    def do(self, text: str, call: _Call) -> str:
        """Run one tool that the user chose on the screen."""
        self._change_chat()
        self.asked_model = False
        self._done = []
        answer = _spoken(self._run(call, text))
        self._router.remember(text, self._done, answer)
        return answer

    def _change_chat(self) -> None:
        turns, self._chat = self._chat, None
        if turns is not None:
            self._router.recall(turns)

    def ask(self, text: str) -> str:
        """Raises what the router raises."""
        self._change_chat()
        self.asked_model = False
        words = _plain(text)
        if _NEW.fullmatch(words):
            self.reset()
            self.on_new_chat()
            return "Started a new conversation."
        self._done = []
        answer = self._answer(words, text)
        if answer is None:
            self.asked_model = True
            return self._router.ask(text)
        # So that "close it again" is understood later.
        self._router.remember(text, self._done, answer)
        if self._cancelled():
            raise RequestCancelled
        return answer

    def reset(self) -> None:
        self._router.reset()

    def set_read_only(self, read_only: bool) -> None:
        self._registry.set_read_only(read_only)

    def close(self) -> None:
        self._on_close()

    def _answer(self, words: str, text: str) -> str | None:
        """Return None for a request that needs the model."""
        if _TIME.fullmatch(words) or _DATE.fullmatch(words):
            result = self._run(("get_time", {}), text)
            day, _, time = result.message.rpartition(", ")
            if not result.ok or not day:
                return _spoken(result)
            return f"It is {time if _TIME.fullmatch(words) else day}."
        if match := _LOUDER.fullmatch(words):
            return self._change_volume(up=bool({"up", "louder"} & set(match.groups())), text=text)
        call = self._find(words)
        if call is None:
            return None
        result = self._run(call, text)
        if call[0] == "close_app" and result.invalid:
            # No window or several match, which the model can sort out. Nothing has run.
            self._done = []
            return None
        return _spoken(result)

    def _find(self, words: str) -> _Call | None:
        for pattern, make in _CALLS:
            if match := re.fullmatch(pattern, words):
                return make(match)
        match = re.fullmatch(r"(open|launch|start|close|quit) (.+)", words)
        if match is None or self._apps is None:
            return None
        # "Open" is nearly always about an app. The other words need its full name.
        # "Open the file" is about something that the model knows from the conversation.
        vague = set(match[2].split()) <= _VAGUE
        by_part = match[1] in {"open", "launch"} and not vague
        look = self._apps.search if by_part else self._apps.exact
        if (app := look(match[2])) is None:
            return None
        if match[1] in {"close", "quit"}:
            return "close_app", {"window": match[2]}
        return "open_app", {"name": app.name}

    def _change_volume(self, *, up: bool, text: str) -> str:
        now = self._run(("get_volume", {}), text)
        if not now.ok or not isinstance(now.data, int):
            return _spoken(now)
        percent = max(0, min(100, now.data + (_VOLUME_STEP if up else -_VOLUME_STEP)))
        return _spoken(self._run(("set_volume", {"percent": percent}), text))

    def _run(self, call: _Call, text: str) -> ActionResult:
        name, args = call
        result = self._registry.execute(name, args, transcript=text, from_model=False)
        self._done.append((name, args, result))
        return result


def _spoken(result: ActionResult) -> str:
    return result.message.removesuffix(NO_RETRY)
