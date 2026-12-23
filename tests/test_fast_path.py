from pathlib import Path

import pytest

from jarvis.actions.apps import AppList
from jarvis.actions.catalog import build_specs
from jarvis.actions.registry import ActionRegistry
from jarvis.actions.windows import InstalledApp
from jarvis.brain.fast_path import Assistant
from jarvis.brain.mock import MockLLM, make_reply
from jarvis.brain.provider import RequestCancelled
from jarvis.brain.router import LLMRouter
from jarvis.config import Settings
from jarvis.safety.audit import AuditLogger
from jarvis.safety.policy import SafetyPolicy
from tests.conftest import NOTEPAD, FakeApprover, FakeBackend, Rows


class Rig:
    def __init__(self, backend: FakeBackend, audit_path: Path) -> None:
        settings = Settings()
        self.approver = FakeApprover()
        self.stopped = False
        self.llm = MockLLM([make_reply("From the model.")] * 3)
        registry = ActionRegistry(
            build_specs(backend, settings, lambda: False),
            SafetyPolicy(settings.tool_overrides),
            self.approver,
            AuditLogger(audit_path),
        )
        self.router = LLMRouter(self.llm, registry)
        self.assistant = Assistant(
            self.router,
            registry,
            AppList(backend, settings.allowed_apps),
            cancelled=lambda: self.stopped,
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
        "Set the volume to 30 and open notepad",
        "play some jazz",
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
    "text", ["Hey Quinn mute", "Hey no, mute", "Okay never, mute", "Tell Quinn, mute"]
)
def test_only_a_name_is_dropped_from_the_start(rig: Rig, text: str) -> None:
    assert rig.ask(text) == "From the model."
