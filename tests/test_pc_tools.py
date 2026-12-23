"""Volume, media keys, clipboard, web addresses, lock and sleep."""

from pathlib import Path
from typing import Any

import pytest

from jarvis.actions.browser import open_url_spec
from jarvis.actions.clipboard import read_clipboard_spec, write_clipboard_spec
from jarvis.actions.media import (
    get_volume_spec,
    press_media_key_spec,
    set_mute_spec,
    set_volume_spec,
)
from jarvis.actions.registry import ActionRegistry, ActionResult, ToolSpec
from jarvis.actions.system import lock_pc_spec, sleep_pc_spec
from jarvis.safety.audit import AuditLogger
from jarvis.safety.policy import SafetyPolicy
from tests.conftest import FakeApprover, FakeBackend


@pytest.fixture
def run(audit_path: Path) -> Any:
    def execute(spec: ToolSpec[Any], **args: object) -> ActionResult:
        registry = ActionRegistry([spec], SafetyPolicy(), FakeApprover(), AuditLogger(audit_path))
        return registry.execute(spec.name, args, transcript="said")

    return execute


def test_volume(run: Any, backend: FakeBackend) -> None:
    assert run(get_volume_spec(backend)).message == "The volume is 40%."
    assert run(set_volume_spec(backend), percent=0).message == "The volume is 0%."
    assert run(set_mute_spec(backend), muted=True).message == "The volume is 0%, but muted."


@pytest.mark.parametrize("percent", [-1, 101, 1.5, None])
def test_volume_stays_in_range(run: Any, backend: FakeBackend, percent: object) -> None:
    assert not run(set_volume_spec(backend), percent=percent).ok
    assert backend.effects == []


def test_media_keys(run: Any, backend: FakeBackend) -> None:
    result = run(press_media_key_spec(backend), key="play_pause")
    assert result.message == "Pressed the play/pause key."
    assert not run(press_media_key_spec(backend), key="enter").ok
    assert backend.effects == [("media", "play_pause")]


def test_lock_and_sleep(run: Any, backend: FakeBackend) -> None:
    assert run(lock_pc_spec(backend)).ok and run(sleep_pc_spec(backend)).ok
    assert backend.effects == [("lock",), ("sleep",)]


def test_clipboard_text_reaches_the_model_but_not_the_log(
    run: Any, backend: FakeBackend, audit_path: Path
) -> None:
    backend.clipboard = "x" * 4001
    result = run(read_clipboard_spec(backend, model_is_local=False))
    assert result.data == "x" * 4000
    assert (
        result.message == "The clipboard holds 4001 characters, of which these are the first 4000."
    )
    assert "xxx" not in audit_path.read_text("ascii")
    backend.clipboard = ""
    assert run(read_clipboard_spec(backend, model_is_local=False)).data is None


@pytest.mark.parametrize("text", ["sk-ant-api03-abcdefghijklmnop1234", "password: hunter2"])
def test_a_copied_secret_is_not_read(
    run: Any, backend: FakeBackend, audit_path: Path, text: str
) -> None:
    backend.clipboard = text
    result = run(read_clipboard_spec(backend, model_is_local=False))
    assert not result.ok and result.data is None and text not in result.message
    assert text not in audit_path.read_text("ascii")


def test_text_marked_by_a_password_manager_is_not_even_opened(
    run: Any, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend.clipboard_private = True
    monkeypatch.setattr(backend, "read_clipboard", lambda: pytest.fail("read"))
    assert not run(read_clipboard_spec(backend, model_is_local=False)).ok


def test_clipboard_write(run: Any, backend: FakeBackend, audit_path: Path) -> None:
    assert run(write_clipboard_spec(backend), text="private words").ok
    assert "private words" not in audit_path.read_text("ascii")
    backend.effects.clear()
    assert run(write_clipboard_spec(backend), text="a\nb").message == "Copied 3 characters."
    for text in ("", "a\0b", "a\rb", "a\u202eb", "x" * 4001):
        assert not run(write_clipboard_spec(backend), text=text).ok
    assert run(write_clipboard_spec(backend), text="a\r\n\u00a0\u200d").ok
    assert backend.effects == [("copy", "a\nb"), ("copy", "a\n\u00a0\u200d")]


@pytest.mark.parametrize(
    ("url", "opened"),
    [
        ("https://example.com", "https://example.com/"),
        ("HTTP://Example.com/a b?q=1#x", "http://example.com/a%20b?q=1#x"),
        ('https://example.com/"&calc', "https://example.com/%22&calc"),
        ("https://b\u00fccher.example/", "https://xn--bcher-kva.example/"),
    ],
)
def test_web_addresses_are_normalized(
    run: Any, backend: FakeBackend, url: str, opened: str
) -> None:
    assert run(open_url_spec(backend), url=url).ok
    assert backend.effects == [("open", opened)]


@pytest.mark.parametrize(
    "url",
    [
        "file:///C:/Windows/System32/calc.exe",
        "javascript:alert(1)",
        "ms-settings:privacy",
        "shell:startup",
        "ftp://example.com",
        r"C:\Windows\System32\calc.exe",
        "example.com",
        "https://",
        "https://user@example.com",
        "https://bank.com:pw@example.com",
        "https://:bank.com@example.com",
        "https://example.com/" + "a" * 3000,
        "",
    ],
)
def test_other_addresses_are_refused(run: Any, backend: FakeBackend, url: str) -> None:
    assert not run(open_url_spec(backend), url=url).ok
    assert backend.effects == []
