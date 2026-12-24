"""Common requests that need no model. They pass the same policy, approval and audit."""

import re
from collections.abc import Callable, Sequence
from datetime import datetime
from urllib.parse import quote_plus

from pydantic import BaseModel

from halo.actions.apps import AppList
from halo.actions.registry import NO_RETRY, ActionRegistry, ActionResult
from halo.actions.screen import find_named
from halo.actions.sums import SumError, calculate, find_conversion, write_numbers
from halo.actions.when import parse_length, parse_schedule, split_request
from halo.brain.provider import RequestCancelled, never_cancelled
from halo.brain.router import DoneCall, LLMRouter

_Call = tuple[str, dict[str, object]]
_VOLUME_STEP = 10
_MAX_PARTS = 4
_NEEDS_WINDOW = frozenset({"close_app", "maximize_window", "minimize_window"})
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
    (rf"(?:play|resume|unpause){_MUSIC}", lambda _: ("press_media_key", {"key": "play"})),
    (rf"pause{_MUSIC}", lambda _: ("press_media_key", {"key": "pause"})),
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
# Also what speech recognition makes of "Halo", and names that people use instead.
_NAME = r"(?:halo|hallo|hallow|quinn|quin|qwen)"
# People have these names too, as in "Travis opened Discord".
_PEOPLE = r"(?:gervais|travis|queen|gwen)"
_PAST = r"(?:open(?:ed|s)|launch(?:ed|es)) "
_POLITE_START = re.compile(
    rf"(?:(?:hey |hi |hello |ok |okay )?(?:{_NAME}|{_PEOPLE}(?! {_PAST}))|please"
    r"|(?:can|could|would|will) you|i (?:want|need|would like) you to|i'd like you to"
    rf"|go ahead and|hello|also|now|then|um|uh|so|just(?! {_PAST})) "
)
# People say the name of the model, and speech recognition gets names wrong, as in "Hey Quinn, open
# Notepad". The comma shows that it is a name. Words that would turn the request around are kept.
_OTHER_NAME = re.compile(
    r"^\s*(?:hey|hi|hello|ok|okay) (?!(?:no|not|never|stop|wait|cancel)\b)\w+, ", re.I
)
_POLITE_END = re.compile(r" (?:halo|hallo|please|now|right now|instead|for me|sir)")


def _plain(text: str) -> str:
    """Drop what speech recognition and politeness add, but keep every word that has a meaning."""
    text = _OTHER_NAME.sub("", text)
    words = " ".join(re.sub(r"[.,!?]+(?=\s|$)", "", text.casefold().replace("’", "'")).split())
    while match := _POLITE_START.match(words):
        words = words[match.end() :]
    while (match := _POLITE_END.search(words)) and match.end() == len(words):
        words = words[: match.start()]
    return words


_OPENS = (
    r"open(?:ed|s)?|launch(?:ed|es)?|start|play|run|load(?: up)?|boot up|fire up|bring up|pull up"
)
_AND = re.compile(r" (?:and then|and|then) ")
_GO = r"(?:go|navigate|switch|get|head)(?: over| back)? to|take me to|show(?: me)?|visit"
_GO_TO = re.compile(rf"(?:{_GO}|open(?:ed|s)?) (?:the |my )?(.+)")
_WEB_ADDRESS = re.compile(
    r"((?:[a-z0-9-]+(?: dot |\.))+(?:com|org|net|io|co|in|uk|tv|gg|dev|app|ai|edu|gov|me))"
)
_KEYS = {
    "enter": "enter",
    "return": "enter",
    "tab": "tab",
    "space": "space",
    "space bar": "space",
    "spacebar": "space",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
}
_PRESS = re.compile(
    rf"(?:press|hit|push|tap)(?: the)? ({'|'.join(_KEYS)}|escape|esc)(?: key| button| arrow)?"
)
_SELECT_ALL = re.compile(r"select (?:all|everything)(?: (?:of )?(?:the |this )?text)?")
_SCROLL = re.compile(
    r"scroll (?:a (?:bit|little) )?(?:further )?(up|down)(?: a (?:bit|little)| more)?"
)
_TYPE = re.compile(r"\b(?:type in|type|write down)[:,]? (?P<text>.+)", re.I | re.S)
_RESIZE = re.compile(
    r"(maximi[sz]e|minimi[sz]e)(?: (?:the |my )?(.+?))?(?: window)?"
    r"|make (?:the |my )?(.+?)(?: window)? (?:full ?screen|bigger)"
)
_SEARCH = re.compile(
    r"(?:search(?: up| for)?|look (?:up|for)) (?P<what>.+) (?:on|in) (?P<site>.+)"
    r"|(?:search|look on) (?P<site2>.+?) for (?P<what2>.+)|google (?P<what3>.+)"
)
_PLAY_IT = (
    r"(?:play|start|watch)(?: it| that| one"
    r"| the (?:first|top|best)(?: (?:one|video|song|result|match))?)"
)
_FIND = r"(?:search(?: up| for)?|find(?: me)?|look (?:up|for))"
_PLAY_FIRST = re.compile(rf"(?:now )?{_PLAY_IT}(?: there| on youtube| now)*")
_PLAY_FOUND = (
    r"(?:play|start|watch)(?: it| that| one"
    r"| the (?:(?:first|top|best) )?(?:one|video|song|result|match)| the (?:first|top|best))?"
)
_THEN = r"(?:and then|and|then)"


_LISTEN = r"(?:i (?:want|would like|wanna) (?:to )?|let me )?(?:hear|listen to)"


def _plays_on(site: str, starts: str) -> re.Pattern[str]:
    site = rf"(?:the )?{site}(?: app)?"
    go_and = rf"(?:{_GO}|go on|open) {site} {_THEN}"
    return re.compile(
        rf"(?:{starts})(?: me)? (?P<what>.+) (?:on|from|in|using|use|via|with) {site}"
        rf"|{go_and} (?:play|put on)(?: me)? (?P<what2>.+?)(?: (?:on|from|in) {site})?"
        rf"|{go_and} {_FIND} (?P<what3>.+) {_THEN} {_PLAY_FOUND}"
        rf"|{_FIND} (?P<what4>.+) on {site} {_THEN} {_PLAY_FOUND}"
        rf"|search {site} for (?P<what5>.+) {_THEN} {_PLAY_FOUND}"
    )


_PLAYS = {
    "play_video": _plays_on("youtube", rf"play|put on(?: some)?|{_LISTEN}"),
    # "Put my video on YouTube" is not about playing it.
    "play_on_spotify": _plays_on(
        "spotify", rf"play|put(?: on)?(?: some)?|start(?: playing)?|{_LISTEN}"
    ),
}
# "I want to hear a joke" is not about a video, so "hear" needs the name of a site.
_PLAY_ANY = re.compile(
    r"(?:play|put on some|(?:i (?:want|would like|wanna) (?:to )?|let me )?listen to)(?: me)? (.+)"
)
_GAMES = (
    r"games?|chess|checkers|tic[ -]?tac[ -]?toe|hangman|trivia|quiz|riddles?"
    r"|(?:20|twenty) questions|rock paper scissors|i spy|truth or dare|would you rather"
    r"|word association"
)
# Such as "play a game with me", "play the last message", "play it louder" or "play dead".
_NO_SONG = re.compile(
    rf"\b(?:{_GAMES}|role|files?|folder|recordings?|messages?|voicemails?|e-?mails?|notes?"
    r"|reminders?|schedule|calendar|sound|with me|for time|against|as|along|back|dead|dumb|safe"
    r"|nice)\b"
    r"|^(?:something|you|your|my|me|more|what|how|why|when|if|from|at|on|in|off|using|with|via|it"
    r"|that|this|them|those|these|the (?:video|movie|film|song|music|clip|episode)"
    r"|(?:louder|quieter|faster|slower)$)\b"
    r"|\b(?:in|on|from) (?:my|the|this) (?:\w+ )?(?:downloads?|desktop|documents|videos|music"
    r"|computer|pc|laptop|drive|usb)\b|\.\w{2,4}$"
)
_ROMAN = {"2": "ii", "3": "iii", "4": "iv", "5": "v", "6": "vi", "7": "vii", "8": "viii"}
# Changes to the list or the way of playing, not something to search for.
_NOT_ON_SPOTIFY = re.compile(
    r"(?:on )?(?:shuffle|repeat|loop)|(?:a |an |my )?new playlist"
    r"|.+ (?:in|into|to|on) (?:(?:the|my|a) )?(?:\w+ )?(?:queue|playlist|library)"
)
_LIKED = re.compile(
    r"(?:play|put on|start) (?:all (?:of )?)?(my (?:liked|saved|favou?rite) (?:songs|music|tracks))"
    r"(?: playlist)?"
)
_RESUMES = re.compile(
    r"(?:(?:the |some |my |this )?(?:music|playback)|(?:and|or) (?:pause|resume|stop))"
)
# What these mean depends on what is open or was said before.
_THING = (
    r"(?:ones?|videos?|songs?|tracks?|results?|clips?|albums?|playlists?|artists?|bands?"
    r"|podcasts?|episodes?)"
)
_POINTS = re.compile(
    rf"(?:(?:it|that|this|them|those|these|something|{_THING}"
    r"|more (?:like|of) (?:this|that|it|them)|(?:the |my |a |an |some |that |this "
    r"|those |these )?(?:(?:first|second|third|fourth|fifth|last|next|previous|same|other|another"
    rf"|current|top|best) )?{_THING}|(?:the )?(?:first|second|third|next|previous|same))"
    r"(?: again)?(?: (?:we|you|i) .+)?)"
)
_OTHER_PLACE = re.compile(
    r" (?:(?:on|from|in|using|use|via|with) (?:youtube|spotify|netflix|soundcloud|vlc|twitch|deezer"
    r"|tidal|apple music|amazon music|prime video|disney|hulu|hbo|crunchyroll|plex|paramount"
    r"|peacock|(?:windows )?media player)\b|(?:in )?full ?screen$)"
)
_SECOND = re.compile(
    r" (?:and then|and|then) (?:open|play|click|start|press|close|show|go|scroll|type|select|tell"
    r"|read|turn|set|mute|unmute|maximi[sz]e|minimi[sz]e|make|pause|resume|stop|skip|lock|restart"
    r"|shut|search|find|look|put|switch|raise|lower|volume"
    r"|quit|launch|write|add|save|shuffle|repeat|loop|like|queue|remind|send)\b"
)
_TYPE_END = re.compile(r"(?:,? (?:for me|please|halo|now))+[.?!]*$", re.I)
_IN_APP = re.compile(r" (?:in|into|on|to) (?:the |my )?(.+)$")
_SEARCHES = {
    "youtube": "https://www.youtube.com/results?search_query=",
    "google": "https://www.google.com/search?q=",
    "the web": "https://www.google.com/search?q=",
    "the internet": "https://www.google.com/search?q=",
    "amazon": "https://www.amazon.com/s?k=",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search=",
    "reddit": "https://www.reddit.com/search/?q=",
    "github": "https://github.com/search?q=",
}
_CLICK = re.compile(r"(?:(?:open|go) and )?(?:click|tap|press|select)(?: on)? (?:the |my )?(.+)")
_PLACE = re.compile(r" (?:in|inside|on|from) (?:the |my |this )?")
_KIND = re.compile(r" (?:button|tab|link|icon|menu|thing|option|section)$")
_SPEED = re.compile(
    r"(?:(?:speak|talk)(?: a (?:bit|little))? (?:more )?"
    r"(?:(slow(?:er|ly)?)|(?:fast(?:er)?|quick(?:er|ly)?))|(slow down)|speed up)"
    r"(?: a (?:bit|little))?"
)
# Answered without the model, which would only make conversation of them.
_UNFINISHED = re.compile(
    rf"|(?:(?:hey |hi |hello |ok |okay )?{_NAME}|just|can you|could you|will you|would you|please"
    r"|i want you to|i need you to|um|uh|so)"
)
_YES = re.compile(r"yes|yeah|yep|yup|sure|go on|do it")
_FINE = re.compile(
    r"ok|okay|right|alright|all right|cool|great|nice|good|fine|got it|i see|perfect"
)
_THANKS = re.compile(
    r"(?:ok |okay |great |cool )?(?:thanks|thank you)(?: (?:so|very) much| a lot)?"
)

_A = r"(?:(?:a|an|my|the|another) )?"
_MAKE = r"(?:(?:set|start|create|make|add|put|give me)(?: up)?(?: me)? )?"
_TIMER = re.compile(
    rf"{_MAKE}{_A}timer (?:for |of )?(?P<when>.+?)(?: (?:for|called|named) (?P<about>.+))?"
    rf"|{_MAKE}{_A}(?P<when2>.+?) timer(?: (?:for|called|named) (?P<about2>.+))?"
    r"|time (?P<when3>.+)"
)
_ALARM = re.compile(
    rf"{_MAKE}{_A}alarm (?P<when>(?:for|at|in|on|every|tomorrow|tonight) .+|\S+)"
    r"|wake me(?: up)? (?P<when2>.+)"
)
_REMIND = re.compile(
    rf"(?:(?P<before>.+) )??(?:remind me|{_MAKE}{_A}reminder(?: for)?) (?P<rest>.+)"
)
_SAID_BEFORE = re.compile(r"\b(?:it|that|this|them|those|these)\b")
_BRIEFING = re.compile(
    rf"(?:give me |read(?: me)? |what(?:'s| is) |start )?{_A}(?:daily |morning |evening )?briefing"
    r"|brief me|what(?:'s| is) on(?: my (?:agenda|schedule))? (?:for )?today"
    r"|(?:what does my day look like|how does my day look|what(?:'s| is) my day(?: look)? like)"
    r"(?: today)?"
)
_BRIEF_LATER = re.compile(
    rf"(?:{_MAKE}{_A}(?:daily |morning |evening )?briefing|brief me) (?P<when>.+)"
)
_KINDS = r"(?P<kind>timer|alarm|reminder|briefing)s?"
_CANCEL = re.compile(
    rf"(?:cancel|delete|remove|stop|clear|turn off|switch off|end) (?P<all>all )?(?:of )?"
    rf"(?:my |the |that |this )?(?P<which>(?:(?!and\b|then\b)\S+ ){{0,5}}?)(?:daily )?{_KINDS}"
    r"(?: (?:to|for|about|at|called) (?P<which2>.+))?"
)
_PLANS = re.compile(
    r"(?:(?:what(?:'s| is| are)|list|show(?: me)?|read(?: me)?|tell me|check"
    r"|do i have(?: any)?) )(?:all )?(?:of )?(?:my |the |any )?"
    r"(?P<what>reminders|alarms|timers|(?:to[- ]?do|task)(?: ?list|s)?|tasks)"
    r"(?: (?:do i have|are set|set))?"
    r"|what(?:'s| is) on my (?P<list>(?:to[- ]?do |task )?list)"
    r"|what (?P<what2>reminders|alarms|timers|tasks|to[- ]?dos) (?:do i have|are (?:set|running))"
    r"|(?P<left>how (?:much time|long) (?:is |do i have )?left(?: on (?:the|my) timer)?"
    r"|(?:how's|how is|check) (?:the|my) timer)"
)
_LIST = r"(?:my |the )?(?:to[- ]?do|todo|task|tasks)(?: list)?|my list"
_ADD_TODO = re.compile(
    rf"(?:add|put|write) (?P<item>.+) (?:to|on|onto|in) (?:{_LIST})"
    rf"|(?:add|create|make) (?:a |an )?(?:new )?(?:to[- ]?do|todo|task)(?: item)?"
    r" (?:to|called) (?P<item2>.+)"
)
_DONE_TODO = re.compile(
    # "Check if the download is finished" is a question.
    rf"(?:mark|tick|cross) (?:off )?(?P<item>.+?)"
    r"(?: (?:as )?(?:done|finished|complete|completed|off))"
    rf"(?: (?:from |on |off )?(?:{_LIST}))?"
    rf"|(?:tick|check|cross) off (?P<item2>.+?)(?: (?:from|on) (?:{_LIST}))?"
)
_REMOVE_TODO = re.compile(rf"(?:remove|delete|take) (?P<item>.+) (?:from|off) (?:{_LIST})")
_REMEMBER = re.compile(r"(?:remember|note(?: down)?|(?:make|take) a note)(?: that|:) (?P<text>.+)")
_DAY = (
    r"(?P<when>today|tonight|tomorrow|this week|(?:for )?the week|(?:for )?the next few days"
    r"|now|right now)"
)
_NOT_CITY = (
    r"\d|\b(?:today|tonight|tomorrow|now|morning|afternoon|evening|night|noon|midnight|week|weekend"
    r"|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b"
)
_WEATHER = re.compile(
    rf"(?:(?:what|how)(?:'s| is|s) |tell me |check |give me )?(?:the )?"
    rf"(?:weather|forecast|temperature)(?: forecast)?(?: like)?(?: outside)?"
    rf"(?: (?:in|for|at) (?!the\b|{_NOT_CITY})(?P<city>(?:(?!{_NOT_CITY}).)+?))?"
    rf"(?: (?:for )?{_DAY})?"
    rf"|(?:will it|is it going to|is it) (?:rain|snow|be (?:hot|cold|warm|sunny)|raining|snowing"
    rf"|hot|cold|warm|sunny)(?: outside)?(?: {_DAY.replace('when', 'when2')})?"
    rf"|how (?:hot|cold|warm) is it(?: outside)?(?: {_DAY.replace('when', 'when3')})?"
    rf"|(?:do|will) i need (?:an umbrella|a coat|a jacket)(?: {_DAY.replace('when', 'when4')})?"
)
_LOOK = re.compile(
    r"(?:(?:can|could) you )?(?:see|look at|check|describe) (?:my|the|this) screen"
    r"(?: (?:for me|and tell me what you see|now|right now))?"
    r"|(?:what do|what can) you see(?: (?:on (?:my|the) screen|right now|now|here))?"
    r"|(?:what is|what's) (?:(?:on|happening on|going on on) (?:my|the) screen)(?: right now| now)?"
    r"|(?:(?:can|could) you )?(?:tell me )?what(?: is|'s)? (?:is )?on (?:my|the) screen"
    r"|what am i (?:looking at|seeing)(?: here)?"
)
_LOOK_QUESTION = "What is on the screen?"
_NO_SCREEN = (
    "I may not look at your screen yet. Turn on Read the active window in Connections, "
    "under Desktop access."
)
_NO_CITY = (
    "The weather is off. Set your city in Connections, under Integrations. "
    "It also needs Device only to be off."
)
_ASKS_SUM = re.compile(
    r"(?:what(?:'s| is)|how much is|calculate|compute|work out|solve) (?P<sum>.+)"
)
_IS_SUM = re.compile(
    r"\S+(?: (?:plus|minus|times|multiplied by|divided by|over|to the power of|[-+*/x×÷]) \S+)+"
)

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


# Opened in the browser, unless an app has the name. The user still approves the address.
_SITES = {
    "youtube": "https://www.youtube.com/",
    "google": "https://www.google.com/",
    "gmail": "https://mail.google.com/",
    "google maps": "https://www.google.com/maps",
    "github": "https://github.com/",
    "netflix": "https://www.netflix.com/",
    "reddit": "https://www.reddit.com/",
    "instagram": "https://www.instagram.com/",
    "facebook": "https://www.facebook.com/",
    "twitter": "https://x.com/",
    "amazon": "https://www.amazon.com/",
    "wikipedia": "https://www.wikipedia.org/",
    "chatgpt": "https://chatgpt.com/",
    "whatsapp": "https://web.whatsapp.com/",
    "spotify": "https://open.spotify.com/",
    "twitch": "https://www.twitch.tv/",
}


class _Seen(BaseModel):
    number: int
    name: str


def _reason(result: ActionResult) -> str:
    """Say why the arguments were refused, without what only the model needs."""
    reason = result.message.rpartition("Value error, ")[2]
    return f"{reason[:1].upper()}{reason[1:]}."


class _Screen(BaseModel):
    """What read_screen returns, as far as it is needed here."""

    snapshot: str
    title: str
    controls: list[_Seen]
    text: list[tuple[int, str]] = []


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
        now: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._router = router
        self._registry = registry
        self._apps = apps
        self._on_close = on_close
        self._cancelled = cancelled
        # The local time, without a zone.
        self._now = now
        # Called on the thread that asks.
        self.on_new_chat = on_new_chat
        self._chat: Sequence[tuple[str, str]] | None = None
        self._done: list[DoneCall] = []
        self._asked_back = False
        # What was searched for on YouTube in the last request, which "play the first one" means.
        self._searched = ""
        # Whether the last answer was the model's, so that "yes" is meant for it.
        self._model_spoke = False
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
            self._model_spoke = bool(turns)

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
        searched, self._searched = self._searched, ""
        if searched and _PLAY_FIRST.fullmatch(words):
            answer: str | None = _spoken(self._run(("play_video", {"query": searched}), text))
        else:
            answer = self._answer(words, text)
        if answer is None:
            self.asked_model = True
            self._asked_back = False
            answer = self._router.ask(text)
            self._asked_back = answer.rstrip().endswith("?")
            self._model_spoke = True
            return answer
        self._asked_back = self._model_spoke = False
        # So that "close it again" is understood later.
        self._router.remember(text, self._done, answer)
        if self._cancelled():
            raise RequestCancelled
        return answer

    def is_complete(self, text: str) -> bool:
        """Whether `text` opens an app by its full name, so that nothing more needs to be said."""
        words = _plain(text)
        match = re.fullmatch(rf"(?:{_OPENS}) (.+)", words)
        if match is None or self._apps is None or self._apps.exact(match[1]) is None:
            return False
        return not self._apps.is_unfinished(match[1])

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
        if not self._asked_back:
            if _UNFINISHED.fullmatch(words) or (_YES.fullmatch(words) and not self._model_spoke):
                return "Go on, I'm listening."
            if _FINE.fullmatch(words):
                return "Alright."
            if _THANKS.fullmatch(words):
                return "Any time."
        if (match := _SPEED.fullmatch(words)) and self._registry.offers("set_speaking_speed"):
            change = "slower" if match[1] or match[2] else "faster"
            return _spoken(self._run(("set_speaking_speed", {"change": change}), text))
        if (answer := self._look(words, text)) is not None:
            return answer
        if (answer := self._answer_daily(words, text)) is not None:
            return answer
        if keys := self._find_keys(words, text):
            result = self._run(keys, text)
            return _reason(result) if result.invalid else _spoken(result)
        if match := _CLICK.fullmatch(words):
            return self._click(match[1], text)
        call = self._find(words)
        # Not in _find, because "open VLC and play my favorite music" is not about Spotify.
        if (match := _LIKED.fullmatch(words)) and self._registry.offers("play_on_spotify"):
            call = "play_on_spotify", {"query": match[1]}
        if call is None:
            answer = self._answer_parts(words, text)
            if answer is None and (match := _GO_TO.fullmatch(words)):
                answer = self._click(match[1], text, needs_place=not re.match(_GO, words))
            return answer
        result = self._run(call, text)
        if call[0] in _NEEDS_WINDOW and result.invalid:
            # No window or several match, which the model can sort out. Nothing has run.
            self._done = []
            return None
        return _spoken(result)

    def _answer_daily(self, words: str, text: str) -> str | None:
        """Answer sums, and what is about the weather, reminders, to-dos and notes."""
        # An answer such as "tomorrow at 7" belongs to what the model asked.
        if self._asked_back:
            return None
        call = self._find_daily(words, text)
        if call is None:
            return None
        if call[0].startswith("get_weather") and not self._registry.offers(call[0]):
            return _NO_CITY
        if not self._registry.offers(call[0]):
            return None
        return _spoken(self._run(call, text))

    def _look(self, words: str, text: str) -> str | None:
        if not _LOOK.fullmatch(words):
            return None
        if not self._registry.offers("look_at_screen"):
            return _NO_SCREEN
        return _spoken(self._run(("look_at_screen", {"question": _LOOK_QUESTION}), text))

    def _find_daily(self, words: str, text: str) -> _Call | None:
        if _SECOND.search(words):
            return None
        if (match := _BRIEF_LATER.fullmatch(words)) and self._is_time(match["when"], early=True):
            return "set_reminder", {"kind": "briefing", "when": match["when"]}
        if _BRIEFING.fullmatch(words):
            return "get_briefing", {}
        if call := self._find_reminder(words, text):
            return call
        if match := _CANCEL.fullmatch(words):
            which = (match["which"] or match["which2"] or "").strip()
            # "All alarms at 7" is asked about if there are several.
            if not which and (match["all"] or words.endswith("s")):
                which = "all"
            return "cancel_reminder", {"kind": match["kind"], "which": which}
        if match := _PLANS.fullmatch(words):
            what = match["what"] or match["what2"] or ""
            known = what if what in {"reminders", "alarms", "timers"} else "todos"
            return "get_plans", {"what": "timers" if match["left"] else known}
        for action, pattern in (
            ("add", _ADD_TODO),
            ("done", _DONE_TODO),
            ("remove", _REMOVE_TODO),
        ):
            if match := pattern.fullmatch(words):
                item = next(value for value in match.groups() if value)
                # "Add it to my list" is about something said before.
                if _POINTS.fullmatch(item):
                    return None
                return "change_todo", {"action": action, "item": _as_said(item, text)}
        if match := _REMEMBER.fullmatch(words):
            fact = _as_said(match["text"], text)
            return "save_memory", {"text": f"{fact[:1].upper()}{fact[1:]}"}
        if match := _WEATHER.fullmatch(words):
            said = next((match[n] for n in ("when", "when2", "when3", "when4") if match[n]), "")
            when = "week" if "week" in said or "days" in said else said
            args: dict[str, object] = {"when": when if when in {"tomorrow", "week"} else "today"}
            if match["city"]:
                return "get_weather_in", {"city": _as_said(match["city"], text), **args}
            return "get_weather", args
        asked = _ASKS_SUM.fullmatch(words)
        if asked or _IS_SUM.fullmatch(write_numbers(words)) or find_conversion(words):
            expression = asked["sum"] if asked else words
            try:
                is_known = bool(find_conversion(expression)) or _is_sum(expression)
            except SumError:
                return None
            return ("calculate", {"expression": expression}) if is_known else None
        return None

    def _find_reminder(self, words: str, text: str) -> _Call | None:
        if match := _TIMER.fullmatch(words):
            parts = match.groupdict()
            when = parts["when"] or parts["when2"] or parts["when3"] or ""
            if parse_length(when):
                about = _as_said(parts["about"] or parts["about2"] or "", text)
                return "set_reminder", {"kind": "timer", "when": when, "about": about}
        if match := _ALARM.fullmatch(words):
            when = re.sub(r"^for ", "", match["when"] or match["when2"])
            if self._is_time(when, early=True):
                return "set_reminder", {"kind": "alarm", "when": when}
        if match := _REMIND.fullmatch(words):
            rest = f"{match['before'] or ''} {match['rest']}".strip()
            split = split_request(rest, self._now())
            # "Remind me to do it at 7" is about something said before.
            if split is None or _SAID_BEFORE.search(split[0]):
                return None
            about, when = split
            return "set_reminder", {"when": when, "about": _as_said(about, text)}
        return None

    def _is_time(self, when: str, *, early: bool) -> bool:
        return parse_schedule(when, self._now(), morning=early) is not None

    def _answer_parts(self, words: str, text: str) -> str | None:
        """Do several things, as in "open Steam and start Counter-Strike 2", if all are clear."""
        for plays in _PLAYS.values():
            # "Open YouTube and play how to make music on Spotify"
            if (match := plays.fullmatch(words)) and _OTHER_PLACE.search(match["what2"] or ""):
                return None
        parts = [_plain(part) for part in _AND.split(words)]
        calls = [call for part in parts if (call := self._find(part))]
        if not 1 < len(parts) == len(calls) <= _MAX_PARTS:
            return None
        for number, call in enumerate(calls):
            opened = [str(c[1]) for c in calls[:number] if c[0] in {"open_app", "open_url"}]
            # "Open Netflix and play Stranger Things" is not about YouTube.
            if call[0] == "play_video" and any("youtube" not in there.lower() for there in opened):
                return None
        if any(call[0] in _NEEDS_WINDOW and call[1] == {"window": "front"} for call in calls[1:]):
            # The window of the app that opens first is not there yet.
            return None
        results: list[str] = []
        for call in calls:
            result = self._run(call, text)
            if result.invalid and not results:
                # Nothing has run, so the model can do all of it.
                self._done = []
                return None
            results.append(_reason(result) if result.invalid else _spoken(result))
        return " ".join(results)

    def _find_keys(self, words: str, text: str) -> _Call | None:
        """Return what to do in the window in front."""
        call: _Call | None = None
        if match := _PRESS.fullmatch(words):
            call = "press_shortcut", {"name": "escape"}
            if key := _KEYS.get(match[1]):
                call = "press_key", {"name": key}
        elif _SELECT_ALL.fullmatch(words):
            call = "press_key", {"name": "select_all"}
        elif match := _SCROLL.fullmatch(words):
            call = "scroll_window", {"direction": match[1]}
        elif re.match(r"(?:type|write down) ", words) and not _AND.search(words):
            typed = _TYPE.search(text)
            if typed and self._registry.offers("press_key"):
                place = _IN_APP.search(words)
                if place and self._apps and self._apps.exact(place[1]):
                    return None
                dictated = typed["text"].strip()
                if re.match(r"\W*(?:.+, )?(?:can|could|will|would) you ", text, re.I):
                    dictated = _TYPE_END.sub("", dictated)
                call = "type_text", {"window": "front", "text": dictated}
        return call if call and self._registry.offers(call[0]) else None

    def _click(self, wanted: str, text: str, *, needs_place: bool = False) -> str | None:
        """Click a control by its name. Return None if it is not clear which one is meant."""
        answer = None
        if self._registry.offers("click_control"):
            answer = self._try_click(wanted, text, needs_place=needs_place)
        if answer is None:
            self._done = []
        return answer

    def _try_click(self, wanted: str, text: str, *, needs_place: bool) -> str | None:
        # "Click sign in on the page" has two places where the name could end.
        for place in reversed(list(_PLACE.finditer(wanted))):
            window = re.sub(r" (?:window|app)$", "", wanted[place.end() :])
            focused = self._run(("focus_window", {"window": window}), text)
            if focused.ok:
                wanted = wanted[: place.start()]
                break
            if not focused.invalid:
                return _spoken(focused)
        else:
            if needs_place:
                return None
        read = self._run(("read_screen", {}), text)
        # Without "click", it may be about something else, as in "show me a joke".
        sure = re.search(r"\b(?:click|tap)\b", text, re.I) is not None
        if not read.ok:
            return _spoken(read) if sure else None
        screen = _Screen.model_validate(read.data)
        if not screen.controls and not screen.text:
            return f"I can't see anything to click in {screen.title}." if sure else None
        controls = [(control.number, control.name) for control in screen.controls]
        for name in (wanted, _KIND.sub("", wanted)):
            found = find_named(controls, screen.text, name)
            if len(found) == 1:
                target = {"snapshot": screen.snapshot, "number": found[0][0]}
                return _spoken(self._run(("click_control", {**target, "name": found[0][1]}), text))
        return None

    def _find(self, words: str) -> _Call | None:
        for pattern, make in _CALLS:
            if match := re.fullmatch(pattern, words):
                return make(match)
        if match := _RESIZE.fullmatch(words):
            bigger = match[1] is None or match[1].startswith("max")
            window = match[2] or match[3] or "front"
            window = "front" if window in {"it", "that"} else window
            return "maximize_window" if bigger else "minimize_window", {"window": window}
        for tool, plays in _PLAYS.items():
            if self._asked_back or not (match := plays.fullmatch(words)):
                continue
            what = next(value for value in match.groups() if value)
            if _POINTS.fullmatch(what) or _SECOND.search(what) or _OTHER_PLACE.search(what):
                return None
            if tool == "play_on_spotify" and (
                _RESUMES.fullmatch(what) or _NOT_ON_SPOTIFY.fullmatch(what)
            ):
                return None
            return tool, {"query": what}
        any_song = None if self._asked_back else _PLAY_ANY.fullmatch(words)
        if any_song and (song := self._find_song(any_song[1])):
            return song
        is_app = self._apps is not None and self._apps.exact(words) is not None
        search = None if is_app or self._asked_back else _SEARCH.fullmatch(words)
        if search and not _SECOND.search(words):
            found = search.groupdict()
            what = next(value for key, value in found.items() if key.startswith("what") and value)
            where = found["site"] or found["site2"] or "google"
            if address := _SEARCHES.get(where):
                self._searched = what if where == "youtube" else ""
                return "open_url", {"url": address + quote_plus(what)}
        if (match := _GO_TO.fullmatch(words)) and (there := self._place(match[1])):
            return there
        # "Halo, open Discord" is often heard as "Halo opened Discord".
        match = re.fullmatch(rf"({_OPENS}|close|quit) (.+)", words)
        if match is None or self._apps is None:
            return None
        opens = match[1].startswith(("open", "launch"))
        # "Open" is nearly always about an app. The other words need its full name.
        # "Open the file" is about something that the model knows from the conversation.
        vague = set(match[2].split()) <= _VAGUE
        by_part = opens and not vague
        look = self._apps.search if by_part else self._apps.exact
        if (app := look(match[2])) is None:
            site = _SITES.get(match[2]) if opens else None
            return ("open_url", {"url": site}) if site else None
        if match[1] in {"close", "quit"}:
            return "close_app", {"window": match[2]}
        return "open_app", {"name": app.name}

    def _find_song(self, what: str) -> _Call | None:
        """Return how to play something without a named place, if it can only be a song or video."""
        unclear = (_POINTS, _RESUMES)
        parts = (_SECOND, _OTHER_PLACE, _NO_SONG)
        if any(p.fullmatch(what) for p in unclear) or any(p.search(what) for p in parts):
            return None
        if self._apps is None or not self._registry.offers("play_video"):
            return None
        # "Play Counter-Strike 2" is about the game, and so is "play GTA 5" for "GTA V".
        roman = re.sub(r"\b[2-8]$", lambda number: _ROMAN[number[0]], what)
        if self._apps.search(what) or self._apps.search(roman):
            return None
        return "play_video", {"query": what}

    def _place(self, name: str) -> _Call | None:
        """Return how to open an app, a well-known site or a spoken web address."""
        if self._apps and (app := self._apps.exact(name)):
            return "open_app", {"name": app.name}
        if site := _SITES.get(name):
            return "open_url", {"url": site}
        if _WEB_ADDRESS.fullmatch(name):
            return "open_url", {"url": f"https://{name.replace(' dot ', '.')}/"}
        return None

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


def _as_said(words: str, text: str) -> str:
    """Return the part of `text` that `words` came from, with its capitals and commas."""
    pattern = r"\W+".join(re.escape(word) for word in words.split())
    found = re.search(rf"(?<!\w){pattern}(?!\w)", text.replace("’", "'"), re.I)
    return found[0] if found and words else words


def _is_sum(expression: str) -> bool:
    calculate(expression)
    # "What is 42" and "what is 9/11" are no sums.
    return re.fullmatch(r"[\d.,]+(?:/[\d.,]+)*", expression) is None


def _spoken(result: ActionResult) -> str:
    return f"{result.message.removesuffix(NO_RETRY)} {result.private}".strip()
