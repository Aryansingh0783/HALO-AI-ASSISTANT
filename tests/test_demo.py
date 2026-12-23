"""`jarvis chat --mock` from the typed words to the fake PC."""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from jarvis import cli
from jarvis.actions import desktop, windows
from jarvis.brain.provider import RequestCancelled
from jarvis.config import Settings, system_directory
from jarvis.safety import approval
from tests.conftest import NOTEPAD, FakeApprover, FakeBackend


@pytest.fixture
def approver(monkeypatch: pytest.MonkeyPatch, backend: FakeBackend) -> FakeApprover:
    approver = FakeApprover()
    monkeypatch.setattr(windows, "WindowsBackend", lambda: backend)
    monkeypatch.setattr(approval, "CliApprovalProvider", lambda: approver)
    monkeypatch.setattr(desktop, "_KEY_GAP_S", 0)
    return approver


def _say(monkeypatch: pytest.MonkeyPatch, *requests: str) -> None:
    lines: Iterator[str] = iter([*requests, "exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    assert cli.main(["chat", "--mock"]) == 0


def test_the_eight_demo_commands(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    backend: FakeBackend,
    approver: FakeApprover,
) -> None:
    _say(
        monkeypatch,
        "what time is it?",
        "open notepad",
        "type Hello",
        "volume",
        "take a screenshot",
        "lock the pc",
        "open example.com",
        "stop",
    )
    shown = capsys.readouterr().out
    for reply in (
        "It is 14:05.",
        "Asked Windows to start notepad.",
        "Typed 5 characters into Untitled - Notepad.",
        "The volume is 40%.",
        "Saved a screenshot as ",
        "Asked Windows to lock the PC.",
        "Asked Windows to open example.com.",
        "Nothing is running.",
    ):
        assert reply in shown
    assert backend.typed == "Hello"
    # A window title came back from typing, so the demo model must ask for the screenshot too.
    assert [r.tool for r in approver.requests] == [
        "open_app",
        "type_text",
        "take_screenshot",
        "lock_pc",
        "open_url",
    ]


@pytest.mark.parametrize(
    ("request_text", "effect"),
    [
        ("Volume 30%.", ("volume", 30)),
        ("set the volume to 30 percent", ("volume", 30)),
        ("mute", ("muted", True)),
        ("unmute", ("muted", False)),
        ("pause the music", ("media", "play_pause")),
        ("Next song", ("media", "next")),
        ("Open example dot com.", ("open", "https://example.com/")),
        ("open http://example.com/a", ("open", "http://example.com/a")),
        ("minimize notepad", ("minimize", NOTEPAD.id)),
        ("focus notepad", ("focus", NOTEPAD.id)),
        ("close notepad", ("close", NOTEPAD.id)),
        ("type the time into notepad", ("focus", NOTEPAD.id)),
        ("copy the password list", ("copy", "the password list")),
        ("sleep", ("sleep",)),
        ("lock windows", ("lock",)),
        ("open notepad.exe", ("launch", str(system_directory() / "notepad.exe"))),
        ("type I am in love", ("focus", NOTEPAD.id)),
    ],
)
def test_demo_phrases(
    monkeypatch: pytest.MonkeyPatch,
    backend: FakeBackend,
    approver: FakeApprover,
    request_text: str,
    effect: tuple[object, ...],
) -> None:
    _say(monkeypatch, request_text)
    assert backend.effects[0] == effect


def test_demo_files(
    monkeypatch: pytest.MonkeyPatch, backend: FakeBackend, approver: FakeApprover
) -> None:
    folder: Path = Settings().workspace_dir
    _say(
        monkeypatch,
        "create file list.txt",
        "rename list.txt to todo.txt",
        "find todo",
        "open todo.txt",
    )
    assert [path.name for path in folder.iterdir()] == ["todo.txt"]
    assert backend.effects == [("open", str(folder.resolve() / "todo.txt"))]


def test_demo_explains_itself(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], approver: FakeApprover
) -> None:
    _say(monkeypatch, "delete my files", "don't mute")
    assert capsys.readouterr().out.count("Demo mode understands") == 2


def test_cancelling_reaches_a_running_tool(backend: FakeBackend, approver: FakeApprover) -> None:
    router = cli._build_router(mock=True, cancelled=lambda: len(backend.typed) == 2)
    with pytest.raises(RequestCancelled):
        router.ask("type hello")
    assert "Typed 2 of 5 characters" in str(router._router.history)
    folder = Settings().workspace_dir
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("x")
    checks = iter([False] * 3)
    router = cli._build_router(mock=True, cancelled=lambda: next(checks, True))
    with pytest.raises(RequestCancelled):
        router.ask("find a")
    assert "stopped early" in str(router._router.history)


def test_opened_apps_do_not_inherit_the_api_key(
    monkeypatch: pytest.MonkeyPatch, approver: FakeApprover
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-private")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "sk-private")
    cli._build_router(mock=True)
    assert "sk-private" not in os.environ.values()
