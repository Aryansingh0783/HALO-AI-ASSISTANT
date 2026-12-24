import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from jarvis.actions.apps import AppList
from jarvis.actions.catalog import build_specs
from jarvis.actions.registry import ActionRegistry
from jarvis.actions.uia import TEXT, Control
from jarvis.actions.windows import InstalledApp
from jarvis.brain.fast_path import Assistant
from jarvis.brain.mock import MockLLM, make_reply
from jarvis.brain.provider import RequestCancelled
from jarvis.brain.router import LLMRouter
from jarvis.config import Settings
from jarvis.safety.audit import AuditLogger
from jarvis.safety.policy import SafetyPolicy
from jarvis.services import youtube
from jarvis.store import Store
from tests.conftest import BROWSER, NOTEPAD, TERMINAL, FakeApprover, FakeBackend, Rows


class Rig:
    def __init__(
        self,
        backend: FakeBackend,
        audit_path: Path,
        *,
        full: bool = False,
        store: Store | None = None,
    ) -> None:
        settings = Settings().model_copy(update={"full_control": full})
        self.approver = FakeApprover()
        self.stopped = False
        self.llm = MockLLM([make_reply("From the model.")] * 3)
        registry = ActionRegistry(
            build_specs(backend, settings, lambda: False, store=store),
            SafetyPolicy(settings.policy_overrides(), full_control=full),
            self.approver,
            AuditLogger(audit_path),
        )
        self.router = LLMRouter(self.llm, registry)
        self.assistant = Assistant(
            self.router,
            registry,
            AppList(backend, settings.allowed_apps),
            cancelled=lambda: self.stopped,
            now=lambda: backend.now().replace(tzinfo=None),
        )

    def ask(self, text: str) -> str:
        return self.assistant.ask(text)


@pytest.fixture
def rig(backend: FakeBackend, audit_path: Path) -> Rig:
    return Rig(backend, audit_path)


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        ("What time is it?", "It is 14:05."),
        ("Hey Jarvis, what's the time please?", "It is 14:05."),
        ("What’s the time?", "It is 14:05."),
        ("What day is it today, Jarvis?", None),
        ("What day is it?", "It is Wednesday 23 December 2026."),
        ("What is the volume?", "The volume is 40%."),
        ("Turn it up.", "The volume is 50%."),
        ("Volume down", "The volume is 30%."),
        ("turn down the volume", "The volume is 30%."),
        ("Louder!", "The volume is 50%."),
    ],
)
def test_questions_and_volume(rig: Rig, text: str, answer: str | None) -> None:
    assert rig.ask(text) == (answer or "From the model.")
    assert len(rig.llm.requests) == (answer is None)


@pytest.mark.parametrize(
    ("text", "effect"),
    [
        ("Set the volume to 30 percent.", ("volume", 30)),
        ("Could you turn the volume down to 20%?", ("volume", 20)),
        ("Mute.", ("muted", True)),
        ("Hey Quinn, mute.", ("muted", True)),
        ("Unmute the speakers", ("muted", False)),
        ("Pause the music", ("media", "play_pause")),
        ("Next song", ("media", "next")),
        ("Skip this track", ("media", "next")),
        ("Previous", ("media", "previous")),
        ("Close Notepad.", ("close", NOTEPAD.id)),
        ("Lock the PC", ("lock",)),
        ("Put the computer to sleep", ("sleep",)),
        ("Restart the PC.", ("restart",)),
        ("Jarvis, reboot my computer now", ("restart",)),
        ("Shut down the computer", ("shut down",)),
        ("Turn off the PC", ("shut down",)),
        ("turn the laptop off please", ("shut down",)),
    ],
)
def test_commands_run_without_the_model(
    rig: Rig, backend: FakeBackend, audit_rows: Rows, text: str, effect: tuple[object, ...]
) -> None:
    rig.ask(text)
    assert backend.effects == [effect] and rig.llm.requests == []
    assert [row["event"] for row in audit_rows()] == ["intent", "ok"]
    assert audit_rows()[0]["transcript"] == text


@pytest.mark.parametrize(
    "text",
    [
        "What time is it in Tokyo?",
        "How do I shut down the PC?",
        "Don't restart the PC",
        "Restart",
        "Shut down",
        "Turn it off",
        "Turn the volume up 10",
        "Volume down 40 percent",
        "Bring it up",
        "open photoshop",
        "Set the volume to 30 and tell me a joke",
        "Don't open notepad and mute",
        "Click the start button",
        "play something nice",
        "Mute my microphone",
        "remind me to lock the pc",
        "the page says: restart the pc",
    ],
)
def test_anything_unclear_goes_to_the_model(rig: Rig, backend: FakeBackend, text: str) -> None:
    assert rig.ask(text) == "From the model."
    assert backend.effects == [] and rig.approver.requests == []


@pytest.mark.parametrize(
    "text", ["Close notepad", "Restart the PC", "Shut down the PC", "Lock the PC"]
)
def test_a_fast_command_still_needs_approval(rig: Rig, backend: FakeBackend, text: str) -> None:
    rig.approver.answer = False
    assert rig.ask(text) == "Not approved."
    assert len(rig.approver.requests) == 1 and backend.effects == []


@pytest.mark.parametrize(
    ("text", "app"),
    [
        ("Open the file manager.", "Microsoft.Windows.Explorer"),
        ("Hey Jarvis, please open Discord", "discord"),
        ("launch cord", "discord"),
        ("start Discord", "discord"),
    ],
)
def test_an_installed_app_opens_at_once(
    rig: Rig, backend: FakeBackend, text: str, app: str
) -> None:
    backend.installed = [
        InstalledApp(name="File Explorer", id="Microsoft.Windows.Explorer"),
        InstalledApp(name="Discord Cord", id="discord"),
    ]
    if "iscord" in text:
        backend.installed[1] = InstalledApp(name="Discord", id="discord")
    assert rig.ask(text).startswith("Opening ")
    assert backend.effects == [("open installed", app)] and not rig.approver.requests


@pytest.mark.parametrize(
    "text",
    ["start call", "close call", "open the file", "open call", "open notepad and type hi"],
)
def test_a_loose_match_is_left_to_the_model(rig: Rig, backend: FakeBackend, text: str) -> None:
    backend.installed = [
        InstalledApp(name="Call of Duty", id="game"),
        InstalledApp(name="File Explorer", id="files"),
    ]
    assert rig.ask(text) == "From the model." and backend.effects == []


def test_the_model_sorts_out_which_window_to_close(rig: Rig, backend: FakeBackend) -> None:
    backend.open_windows.append(NOTEPAD.model_copy(update={"id": 999, "title": "Todo - Notepad"}))
    assert rig.ask("Close notepad") == "From the model."
    assert backend.effects == []


def test_many_instant_commands_also_fill_the_conversation(rig: Rig) -> None:
    rig.router._max_context_tokens = 500
    for _ in range(10):
        rig.ask("mute")
    assert rig.ask("hello").startswith("Starting a fresh conversation.")
    assert len(rig.llm.requests[0]) == 1


def test_an_impossible_volume_is_refused(rig: Rig, backend: FakeBackend) -> None:
    assert rig.ask("volume 300").startswith("Invalid arguments")
    assert backend.effects == []


def test_the_volume_stays_within_its_limits(rig: Rig, backend: FakeBackend) -> None:
    backend.set_volume(95)
    assert rig.ask("louder") == "The volume is 100%."
    backend.set_volume(4)
    assert rig.ask("quieter") == "The volume is 0%."


def test_the_model_knows_what_was_done_before(rig: Rig) -> None:
    rig.ask("mute")
    rig.ask("and now?")
    request, call, result, answer = rig.llm.requests[0][:4]
    assert request == {"role": "user", "content": "mute"}
    assert answer == {"role": "assistant", "content": "The volume is 40%, but muted."}
    used, returned = list(call["content"])[0], list(result["content"])[0]
    assert isinstance(used, dict) and used["type"] == "tool_use"
    assert isinstance(returned, dict) and returned["type"] == "tool_result"
    assert (used["name"], used["input"]) == ("set_mute", {"muted": True})
    assert returned["tool_use_id"] == used["id"] and returned["is_error"] is False


def test_a_new_conversation_forgets_the_old_one(rig: Rig) -> None:
    rig.ask("mute")
    assert rig.ask("Start a new conversation.") == "Started a new conversation."
    assert rig.router.history == []


def test_a_stopped_command_gives_no_answer(rig: Rig) -> None:
    rig.stopped = True
    with pytest.raises(RequestCancelled):
        rig.ask("what time is it")


@pytest.mark.parametrize(
    "text", ["Hey Bruno mute", "Hey no, mute", "Okay never, mute", "Tell Quinn, mute"]
)
def test_only_a_name_is_dropped_from_the_start(rig: Rig, text: str) -> None:
    assert rig.ask(text) == "From the model."


@pytest.mark.parametrize(
    "text",
    [
        "Quinn opened Discord.",
        "Jarvis opened discord",
        "Travis, open Discord please",
        "Hey Quinn open discord",
        "I want you to open Discord",
        "Go ahead and launch Discord",
        "Bring up Discord",
        "Will you just open up Discord for me?",
    ],
)
def test_a_misheard_or_wordy_request_opens_the_app_without_the_model(
    rig: Rig, backend: FakeBackend, text: str
) -> None:
    backend.installed = [InstalledApp(name="Discord", id="discord")]
    assert rig.ask(text) == "Opening Discord."
    assert backend.effects == [("open installed", "discord")]


@pytest.mark.parametrize(
    "text",
    ["Don't open Discord", "Who opened Discord", "Just opened Discord", "Travis opened Discord"],
)
def test_a_sentence_about_an_app_does_not_open_it(
    rig: Rig, backend: FakeBackend, text: str
) -> None:
    backend.installed = [InstalledApp(name="Discord", id="discord")]
    assert rig.ask(text) == "From the model." and backend.effects == []


def test_a_known_site_opens_after_approval_unless_an_app_has_its_name(
    rig: Rig, backend: FakeBackend
) -> None:
    rig.ask("Open YouTube")
    assert [request.tool for request in rig.approver.requests] == ["open_url"]
    assert backend.effects == [("open", "https://www.youtube.com/")]


def test_only_the_full_name_of_an_app_completes_a_request(
    rig: Rig, backend: FakeBackend, audit_path: Path
) -> None:
    backend.installed = [InstalledApp(name="Visual Studio Code", id="code")]
    assert rig.assistant.is_complete("Quinn, open Visual Studio Code.")
    for text in ("Open Visual", "Open", "Close notepad", "Open YouTube", "What time is it?"):
        assert not rig.assistant.is_complete(text)
    backend.installed.append(InstalledApp(name="Visual Studio", id="vs"))
    rig.assistant = Rig(backend, audit_path).assistant
    assert not rig.assistant.is_complete("Open Visual Studio")


STEAM = InstalledApp(name="Steam", id="steam")
GAME = InstalledApp(name="Counter-Strike 2", id="cs2")


@pytest.mark.parametrize(
    ("text", "opened"),
    [
        ("Play Counter Strike 2", ["cs2"]),
        ("Can you start up Counter-Strike 2?", ["cs2"]),
        ("Can you open Steam and start up Counter Strike 2?", ["steam", "cs2"]),
        ("Open Steam, then play Counter Strike 2.", ["steam", "cs2"]),
    ],
)
def test_a_game_starts_directly(
    rig: Rig, backend: FakeBackend, text: str, opened: list[str]
) -> None:
    backend.installed = [STEAM, GAME]
    rig.ask(text)
    assert backend.effects == [("open installed", app) for app in opened]
    assert rig.llm.requests == [] and rig.approver.requests == []


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        ("Okay.", "Alright."),
        ("Yeah,", "Go on, I'm listening."),
        ("Can you just", "Go on, I'm listening."),
        ("Thank you, Jarvis!", "Any time."),
    ],
)
def test_a_word_in_passing_needs_no_model(rig: Rig, text: str, answer: str) -> None:
    assert rig.ask(text) == answer and rig.llm.requests == []


def test_yes_answers_the_question_of_the_model(rig: Rig) -> None:
    rig.llm = MockLLM([make_reply("Shall I open it?"), make_reply("Done.")])
    rig.router._provider = rig.llm
    rig.ask("something odd")
    assert rig.ask("Yes.") == "Done."


def _button(name: str, y: int) -> Control:
    return Control(handle=y, role="button", name=name, x=100, y=y, width=80, height=20)


@pytest.mark.parametrize(
    "text",
    [
        "Click library",
        "I would like you to open and click library in my Notepad window",
        "Press the Library button in Notepad",
    ],
)
def test_a_named_button_is_clicked_without_the_model(
    backend: FakeBackend, audit_path: Path, text: str
) -> None:
    rig = Rig(backend, audit_path, full=True)
    backend.foreground = NOTEPAD.id
    backend.controls = [_button("Store", 100), _button("Library", 200)]
    assert rig.ask(text).startswith("Clicked Library in ")
    assert rig.llm.requests == [] and rig.approver.requests == []


def test_clicking_says_when_there_is_nothing_to_click(
    backend: FakeBackend, audit_path: Path
) -> None:
    rig = Rig(backend, audit_path, full=True)
    backend.foreground = NOTEPAD.id
    assert "can't see anything to click" in rig.ask("Click library")


def test_an_unclear_button_is_left_to_the_model(backend: FakeBackend, audit_path: Path) -> None:
    rig = Rig(backend, audit_path, full=True)
    backend.foreground = NOTEPAD.id
    backend.controls = [_button("Play now", 100), _button("Play later", 200)]
    assert rig.ask("Click play") == "From the model."


def test_nothing_asks_with_full_control(backend: FakeBackend, audit_path: Path) -> None:
    rig = Rig(backend, audit_path, full=True)
    backend.foreground = NOTEPAD.id
    backend.controls = [_button("Buy now", 100)]
    assert rig.ask("Click buy now").startswith("Clicked Buy now")
    rig.ask("Press enter")
    rig.ask("Restart the PC")
    assert ("key", "enter") in backend.effects and rig.approver.requests == []


def _text(name: str, y: int) -> Control:
    return _button(name, y).model_copy(update={"role": TEXT})


@pytest.mark.parametrize(
    "text", ["Go to my library in Notepad", "Now can you navigate to library?", "Click library"]
)
def test_words_in_the_picture_are_clicked_with_the_mouse(
    backend: FakeBackend, audit_path: Path, text: str
) -> None:
    rig = Rig(backend, audit_path, full=True)
    backend.foreground = NOTEPAD.id
    backend.texts = [_text("STORE", 100), _text("LIBRARY", 200)]
    assert rig.ask(text).startswith("Clicked LIBRARY in ")
    assert ("click", 140, 210) in backend.effects
    assert rig.llm.requests == [] and rig.approver.requests == []


@pytest.mark.parametrize(
    ("text", "effect"),
    [
        ("Press the down arrow", ("key", "down")),
        ("Press escape", ("shortcut", "escape")),
        ("Select all the text", ("key", "select_all")),
        ("Scroll down a bit", ("scroll", 500, 500, -5)),
        ("Maximize the window.", ("maximize", NOTEPAD.id)),
        ("Can you minimize Chrome?", ("minimize", BROWSER.id)),
        ("Go to YouTube", ("open", "https://www.youtube.com/")),
        ("Open amazon dot com", ("open", "https://amazon.com/")),
        ("Go to WhatsApp", ("open", "https://web.whatsapp.com/")),
        (
            "Search for lo-fi beats on YouTube",
            ("open", "https://www.youtube.com/results?search_query=lo-fi+beats"),
        ),
        (
            "Google the best pizza & pasta",
            ("open", "https://www.google.com/search?q=the+best+pizza+%26+pasta"),
        ),
    ],
)
def test_the_window_in_front_and_the_web_need_no_model_or_approval(
    backend: FakeBackend, audit_path: Path, text: str, effect: tuple[object, ...]
) -> None:
    rig = Rig(backend, audit_path, full=True)
    backend.foreground = NOTEPAD.id
    rig.ask(text)
    assert effect in backend.effects
    assert rig.llm.requests == [] and rig.approver.requests == []


def test_dictated_text_keeps_its_capitals(backend: FakeBackend, audit_path: Path) -> None:
    rig = Rig(backend, audit_path, full=True)
    backend.foreground = NOTEPAD.id
    rig.ask("Jarvis, type Hello World!")
    assert backend.typed == "Hello World!" and rig.approver.requests == []


def test_a_refusal_is_said_in_plain_words(backend: FakeBackend, audit_path: Path) -> None:
    rig = Rig(backend, audit_path, full=True)
    backend.foreground = NOTEPAD.id
    backend.elevated = {NOTEPAD.id}
    answer = rig.ask("Press escape")
    assert "administrator" in answer and "Invalid" not in answer and "Value error" not in answer


def test_file_names_are_not_web_addresses(backend: FakeBackend, audit_path: Path) -> None:
    rig = Rig(backend, audit_path, full=True)
    rig.ask("open todo.txt")
    assert not any(effect[0] == "open" for effect in backend.effects)


def test_a_part_of_a_button_name_is_left_to_the_model(
    backend: FakeBackend, audit_path: Path
) -> None:
    rig = Rig(backend, audit_path, full=True)
    backend.foreground = NOTEPAD.id
    backend.controls = [_button("Save file", 100)]
    assert rig.ask("Click file") == "From the model."


def test_yes_after_a_statement_of_the_model_reaches_it(rig: Rig) -> None:
    rig.ask("something odd")
    asked = len(rig.llm.requests)
    rig.ask("do it")
    assert len(rig.llm.requests) == asked + 1


def test_several_requests_go_to_the_model_if_the_first_is_unclear(
    rig: Rig, backend: FakeBackend
) -> None:
    backend.open_windows = [TERMINAL]
    assert rig.ask("Close notepad and mute") == "From the model."
    assert backend.effects == []


@pytest.mark.parametrize("text", ["Minimize it", "Minimize that window"])
def test_it_is_the_window_in_front(backend: FakeBackend, audit_path: Path, text: str) -> None:
    rig = Rig(backend, audit_path, full=True)
    backend.open_windows = [NOTEPAD, BROWSER.model_copy(update={"title": "GitHub - that site"})]
    backend.foreground = NOTEPAD.id
    rig.ask(text)
    assert backend.effects == [("minimize", NOTEPAD.id)]


@pytest.mark.parametrize(
    "text",
    [
        "Show me a joke",
        "Show me how to cook rice",
        "Press F5",
        "Open notepad and maximize it",
        "Google cats and open the first link",
        "Search Amazon for lofi and play the first one",
        "Play it on YouTube",
        "Play the first one on YouTube",
        "Play that song on YouTube",
        "Play the song we talked about on YouTube",
        "Play lofi on YouTube and cats on Spotify",
        "Play that song on Spotify",
        "Open YouTube and play lofi on Spotify",
        "Open VLC and play my favorite music",
        "Open Spotify and play lofi and quit Discord",
        "Play lofi and add it to my queue on Spotify",
        "Play this album on Spotify",
        "Play my last playlist on Spotify",
        "Play more like this on Spotify",
        "Play some music on Spotify",
        "Play some music",
        "I want to hear a joke",
        "Listen to my messages",
        "Play it louder",
        "Play it from the start",
        "Play the video on my desktop",
        "Play song.mp3",
        "Play lofi using VLC",
        "Play Stranger Things on Hulu",
        "Play tic tac toe",
        "Play 20 questions",
        "Play on Spotify",
        "Put lofi in the queue on Spotify",
        "Put shuffle on Spotify",
        "Open Netflix and play Stranger Things",
        "Open VLC and play Inception",
        "Play a game with me",
        "Play that again",
        "Put my holiday video on YouTube",
        "Play lofi on Netflix",
        "Play the recording",
        "Play lofi on Spotify and cats on YouTube",
        "Search Google for lofi and play it",
        "Play the next video on YouTube",
        "Play lofi on YouTube and maximize it",
        "Look at my pull request on GitHub",
        "Type hello in Notepad",
    ],
)
def test_what_is_not_clear_reaches_the_model(
    backend: FakeBackend, audit_path: Path, text: str
) -> None:
    rig = Rig(backend, audit_path, full=True)
    backend.foreground = BROWSER.id
    assert rig.ask(text) == "From the model."
    assert backend.effects == []


@pytest.mark.parametrize(
    ("text", "typed"),
    [
        ("Type in hello world", "hello world"),
        ("Can you type hello for me, please?", "hello"),
        ("Type see you now", "see you now"),
    ],
)
def test_only_the_dictated_words_are_typed(
    backend: FakeBackend, audit_path: Path, text: str, typed: str
) -> None:
    rig = Rig(backend, audit_path, full=True)
    backend.foreground = BROWSER.id
    rig.ask(text)
    assert backend.typed == typed


def test_the_name_of_an_app_can_be_an_answer(backend: FakeBackend, audit_path: Path) -> None:
    rig = Rig(backend, audit_path, full=True)
    backend.installed = [InstalledApp(name="Google Chrome", id="chrome")]
    assert rig.ask("Google Chrome") == "From the model." and backend.effects == []


def test_text_with_the_exact_name_beats_a_button_that_only_begins_with_it(
    backend: FakeBackend, audit_path: Path
) -> None:
    rig = Rig(backend, audit_path, full=True)
    backend.foreground = NOTEPAD.id
    backend.controls = [_button("Store tags", 300)]
    backend.texts = [_text("STORE", 100)]
    assert rig.ask("Click store").startswith("Clicked STORE in ")


@pytest.mark.parametrize(
    "text",
    [
        "Play lofi beats on YouTube",
        "Play lofi beats",
        "Put on some lofi beats",
        "I want to listen to lofi beats",
        "I want to hear lofi beats on YouTube",
        "Can you put on lofi beats on YouTube?",
        "Go on YouTube and play lofi beats",
        "Open YouTube and play lofi beats",
        "Search YouTube for lofi beats and play the first one",
        "Find me lofi beats on YouTube and play it",
        "Search YouTube for lofi beats and play the video",
        "Look up lofi beats on YouTube and play",
        "Open YouTube and play lofi beats on YouTube",
        "Go to YouTube and search for lofi beats and play the first video",
    ],
)
def test_a_video_is_played_without_the_model(
    backend: FakeBackend, audit_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    searches: list[str] = []
    monkeypatch.setattr(youtube, "find_video", lambda query, _: searches.append(query))
    rig = Rig(backend, audit_path, full=True)
    rig.ask(text)
    assert searches == ["lofi beats"] and rig.llm.requests == []


def test_a_song_that_sounds_like_a_position_is_played(
    backend: FakeBackend, audit_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    searches: list[str] = []
    monkeypatch.setattr(youtube, "find_video", lambda query, _: searches.append(query))
    Rig(backend, audit_path, full=True).ask("Play Last Christmas on YouTube")
    assert searches == ["last christmas"]


def test_the_first_one_is_from_the_search_right_before(
    backend: FakeBackend, audit_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    searches: list[str] = []
    monkeypatch.setattr(youtube, "find_video", lambda query, _: searches.append(query))
    rig = Rig(backend, audit_path, full=True)
    rig.ask("Search for cat videos on YouTube")
    rig.ask("Now play the first one")
    assert searches == ["cat videos"] and rig.llm.requests == []
    rig.ask("Search for cat videos on YouTube")
    rig.ask("What time is it?")
    assert rig.ask("Play the first one") == "From the model."
    assert searches == ["cat videos"]


@pytest.mark.parametrize(
    ("text", "path"),
    [
        ("Play Bohemian Rhapsody on Spotify", "search/bohemian%20rhapsody"),
        ("I want to hear Bohemian Rhapsody, use Spotify", "search/bohemian%20rhapsody"),
        ("Put some Bohemian Rhapsody on Spotify for me", "search/bohemian%20rhapsody"),
        ("Start playing Bohemian Rhapsody on Spotify", "search/bohemian%20rhapsody"),
        ("Could you start my liked songs in Spotify please", "collection/tracks"),
        ("Open Spotify and play Bohemian Rhapsody", "search/bohemian%20rhapsody"),
        ("Play my liked songs in Spotify", "collection/tracks"),
        ("Play my liked songs", "collection/tracks"),
        ("Play all my liked songs", "collection/tracks"),
        ("Play my likes on Spotify", "collection/tracks"),
        ("Open Spotify and play my liked songs", "collection/tracks"),
        ("Go to Spotify and find Bohemian Rhapsody and play it", "search/bohemian%20rhapsody"),
    ],
)
def test_spotify_plays_without_the_model(
    backend: FakeBackend,
    audit_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    path: str,
) -> None:
    now = [0.0]
    monkeypatch.setattr(time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    rig = Rig(backend, audit_path, full=True)
    rig.ask(text)
    assert backend.effects == [("open", f"https://open.spotify.com/{path}")]
    assert rig.llm.requests == []


def test_a_song_and_the_volume_are_both_done(
    backend: FakeBackend, audit_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    searches: list[str] = []
    monkeypatch.setattr(youtube, "find_video", lambda query, _: searches.append(query))
    rig = Rig(backend, audit_path, full=True)
    rig.ask("Play lofi beats and set the volume to 20")
    assert searches == ["lofi beats"] and ("volume", 20) in backend.effects
    assert rig.llm.requests == []


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    store = Store(tmp_path / "jarvis.db")
    yield store
    store.close()


@pytest.fixture
def daily(backend: FakeBackend, audit_path: Path, store: Store) -> Rig:
    return Rig(backend, audit_path, store=store)


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        ("Set a timer for 10 minutes", "Timer set for 10 minutes."),
        ("Set a timer for 5 minutes for the pasta.", "Timer set for 5 minutes. The pasta."),
        ("Wake me up at 7", "Alarm set for 07:00 tomorrow."),
        ("Remind me to call Dr. Smith at 5 pm", "set for 17:00 today. Call Dr. Smith."),
        ("In ten minutes remind me to check the oven", "14:15 today. Check the oven."),
        ("Brief me every weekday at 8", "Daily briefing set for 08:00 every weekday."),
        ("What are my reminders?", "You have 0 reminders."),
        ("Cancel the timer", "There is no timer to cancel."),
        ("Add milk to my to-do list", "Added to your to-do list. Milk."),
        ("Remember that Anna likes tea", "Saved to memory."),
        ("Give me my briefing", "Good afternoon."),
        ("What's 12 times 7?", "84"),
        ("5 miles in km", "kilometres"),
        ("What's the weather?", "The weather is off."),
        ("Will it rain tomorrow?", "The weather is off."),
        ("What's the weather for tonight?", "The weather is off."),
        ("What's the weather in New York tomorrow?", "The weather is off."),
        ("Add a task to call the bank", "Added to your to-do list. Call the bank."),
    ],
)
def test_daily_requests_skip_the_model(daily: Rig, text: str, answer: str) -> None:
    assert answer in daily.ask(text)
    assert daily.llm.requests == []


@pytest.mark.parametrize(
    "text",
    [
        "Remind me to call Mum",
        "Remind me to do it at 7",
        "Add it to my list",
        "Remember to buy milk",
        "What is 9/11?",
        "What is the temperature of the sun?",
        "Set a timer for 5 minutes and open Notepad",
        "Remind me to take my pills in the morning and evening",
        "Check if the download is finished",
        "Check that the update is complete",
        "Make a task list app in Python",
        "Create a task for tomorrow",
        "What's the weather for Friday?",
        "What's the weather in London on Friday?",
        "What's the temperature at 5?",
    ],
)
def test_unclear_daily_requests_go_to_the_model(daily: Rig, store: Store, text: str) -> None:
    daily.ask(text)
    assert daily.llm.requests and not store.reminders() and not store.todos()


def test_what_is_to_be_kept_stays_out_of_the_audit_log(daily: Rig, audit_path: Path) -> None:
    daily.ask("Remind me to see the oncologist at 5 pm")
    daily.ask("Remember that the oncologist is on level two")
    daily.ask("What are my reminders?")
    assert "oncologist" not in audit_path.read_text("ascii")


def test_all_of_some_kind_is_not_all(daily: Rig, store: Store) -> None:
    daily.ask("Remind me to call work at 5 pm")
    daily.ask("Remind me to take my pills at 6 pm")
    daily.ask("Cancel all reminders about work")
    assert [item.body for item in store.reminders()] == ["take my pills"]
    daily.ask("Cancel all my reminders")
    assert store.reminders() == []
