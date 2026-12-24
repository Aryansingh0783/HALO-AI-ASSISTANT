"""One Halo for each data folder, the crash log, and the folders of the installed program."""

import logging
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from halo import cli
from halo.config import _installed_home
from halo.ui import instance as instance_module
from halo.ui.crash_log import log_crashes
from halo.ui.instance import Instance, quit_running
from tests.test_ui import pump


def test_a_second_start_shows_the_first(qt: QApplication, tmp_path: Path) -> None:
    orders: list[str] = []
    first = Instance(tmp_path)
    assert first.claim()
    first.on("show", lambda: orders.append("show"))
    first.on("quit", lambda: orders.append("quit"))
    again = (
        "import sys; from pathlib import Path; from PySide6.QtCore import QCoreApplication;"
        "from halo.ui.instance import Instance; app = QCoreApplication([]);"
        "sys.exit(3 if Instance(Path(sys.argv[1])).claim() else 0)"
    )
    second = subprocess.Popen([sys.executable, "-c", again, str(tmp_path)])  # noqa: S603
    deadline = time.monotonic() + 20
    while second.poll() is None and time.monotonic() < deadline:
        pump()
        time.sleep(0.01)
    pump()
    assert second.returncode == 0 and orders == ["show"]
    first.release()
    third = Instance(tmp_path)
    assert third.claim()
    third.release()


def test_two_data_folders_do_not_meet(qt: QApplication, tmp_path: Path) -> None:
    one, two = Instance(tmp_path / "a"), Instance(tmp_path / "b")
    assert one.claim() and two.claim()
    one.release()
    two.release()


def test_quit_waits_until_the_other_one_ended(
    qt: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert quit_running(tmp_path)
    running = Instance(tmp_path)
    assert running.claim()
    monkeypatch.setattr(instance_module, "send", lambda *_: False)
    assert not quit_running(tmp_path, wait_s=0.2)

    def leave(_: Path, order: str) -> bool:
        assert order == "quit"
        running.release()
        return True

    monkeypatch.setattr(instance_module, "send", leave)
    assert quit_running(tmp_path)


def test_a_crash_is_logged_without_what_the_user_said(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "excepthook", lambda *_: None)
    monkeypatch.setattr(threading, "excepthook", lambda _: None)
    log_crashes(tmp_path / "logs")
    try:
        raise ValueError("my private request")
    except ValueError as error:
        sys.excepthook(type(error), error, error.__traceback__)

    def fail() -> None:
        raise KeyError("my other secret")

    thread = threading.Thread(target=fail)
    thread.start()
    thread.join()
    for handler in logging.getLogger("halo.crash").handlers[:]:
        logging.getLogger("halo.crash").removeHandler(handler)
        handler.close()
    text = (tmp_path / "logs/halo.log").read_text("utf-8")
    assert "ValueError" in text and "KeyError" in text and "test_instance.py" in text
    assert "private" not in text and "secret" not in text


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("﻿{tmp}/my data\r\n", "{tmp}/my data"),
        ("", "{tmp}/local/Halo"),
        ("data", "{tmp}/local/Halo"),
        ("{tmp}/program/data", "{tmp}/local/Halo"),
    ],
)
def test_the_data_folder_is_the_one_chosen_in_the_installer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, written: str, expected: str
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    program = tmp_path / "program"
    program.mkdir()
    assert _installed_home(program) == tmp_path / "local/Halo"
    (program / "data-folder.txt").write_text(written.format(tmp=tmp_path), "utf-8")
    assert _installed_home(program) == Path(expected.format(tmp=tmp_path))


def test_the_installed_program_opens_its_window(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[bool] = []
    monkeypatch.setattr(cli, "IS_PACKAGED", True)

    def start(*, mock: bool, hidden: bool) -> int:
        started.append(hidden)
        return 0

    monkeypatch.setattr(cli, "_ui", start)
    monkeypatch.setattr(sys, "argv", ["Halo.exe"])
    assert cli.main() == 0
    monkeypatch.setattr(sys, "argv", ["Halo.exe", "ui", "--hidden"])
    assert cli.main() == 0
    assert started == [False, True]
