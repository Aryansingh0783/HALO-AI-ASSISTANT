"""The real approval card, drawn by the web engine without a screen."""

import json
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from jarvis.actions import win32
from jarvis.ui.web.desk import PAGE
from jarvis.ui.web.host import WebHost
from jarvis.ui.web.placement import CARD, card_height

LOOK = """(() => {
  const box = document.querySelector('#review-context')
  const end = box.getBoundingClientRect().bottom
  const approve = document.querySelector('[data-action=approve]')
  const rows = [...box.children].map((row) => [row.textContent, row.getBoundingClientRect().bottom])
  return JSON.stringify({
    shown: rows.filter(([, bottom]) => bottom <= end + 2).map(([text]) => text),
    names: [...box.querySelectorAll('b')].map((name) => name.textContent),
    approve: !approve.disabled,
    says: approve.textContent.trim(),
  })
})()"""


@pytest.fixture
def host(qt: QApplication, monkeypatch: pytest.MonkeyPatch) -> Iterator[WebHost]:
    monkeypatch.setattr(win32, "mark_as_jarvis", lambda _: None)
    host = WebHost(PAGE, protect=False)
    asked: list[str] = []
    theme = {"theme": "light", "omarchy": None, "omarchy_available": False}

    def called(surface: str, call: int, op: str, _: str) -> None:
        host.reply(surface, call, True, theme if op == "appearance" else None)
        if surface == "confirm" and op == "card":
            asked.append(op)

    host.called.connect(called)
    host.load()
    until(lambda: asked)
    yield host
    host.close()


def until(done: Callable[[], object], seconds: float = 20) -> None:
    loop, check = QEventLoop(), QTimer()
    check.timeout.connect(lambda: loop.quit() if done() else None)
    check.start(20)
    QTimer.singleShot(round(seconds * 1000), loop.quit)
    loop.exec()
    assert done()


def run(host: WebHost, script: str) -> Any:
    got: list[Any] = []
    host._pages["confirm"].runJavaScript(script, 0, got.append)
    until(lambda: got)
    return got[0]


def show(host: WebHost, details: list[tuple[str, str]], lines: int) -> Callable[[], Any]:
    host.emit(
        "confirm",
        "review",
        {
            "nonce": "n",
            "label": "Click control",
            "context": "c",
            "reason": "A click can send something.",
            "details": [{"label": label, "value": value} for label, value in details],
            "probability": None,
            "expires": round(time.time() * 1000) + 45_000,
        },
    )
    host.show_card(card_height(lines))
    return lambda: json.loads(run(host, LOOK))


def test_a_short_request_is_seen_whole_and_can_be_approved(host: WebHost) -> None:
    details = [
        ("Snapshot", "Your account - Browser\nbrowser.exe, window 123456"),
        ("Number", "14"),
        ("Name", "Delete account"),
        ("", "Click one control from the last read_screen. Refused if it moved since then."),
    ]
    look = show(host, details, 7)
    until(lambda: look()["approve"])
    assert len(look()["shown"]) == 4 and look()["shown"][2] == "Name Delete account"
    assert host._views["confirm"].height() > CARD[1]


def test_a_long_request_must_be_read_to_the_end(host: WebHost) -> None:
    # A value cannot pass for another argument, because only names are elements of their own.
    look = show(host, [("Text", "Window: Notes\n" + "x\n" * 200), ("Path", "a.txt")], 200)
    until(lambda: "Scroll" in look()["says"])
    assert look()["names"] == ["Text", "Path"] and not look()["approve"]
    run(host, "document.querySelector('#review-context').scrollTop = 1e6")
    until(lambda: look()["approve"])
    assert look()["says"] == "Approve once"
