from types import SimpleNamespace

import pytest

from jarvis.audio import hotkey
from jarvis.audio.hotkey import PTT_KEYS, HotkeyMonitor

_KEY, _ESC = PTT_KEYS["right ctrl"], 0x1B


class Keyboard:
    def __init__(self, *held: int) -> None:
        self.held = set(held)
        self.asked: set[int] = set()
        self.events: list[str] = []
        self.monitor = HotkeyMonitor(
            "right ctrl",
            on_press=lambda _: self.events.append("press"),
            on_release=lambda _: self.events.append("release"),
            on_escape=lambda: self.events.append("escape"),
            is_down=self._is_down,
        )

    def _is_down(self, key: int) -> bool:
        self.asked.add(key)
        return key in self.held

    def hold(self, *keys: int) -> None:
        self.held = set(keys)
        self.monitor.poll()
        self.monitor.poll()


def test_each_press_and_release_is_reported_once() -> None:
    keyboard = Keyboard()
    keyboard.hold(_KEY)
    keyboard.hold(_KEY, _ESC)
    keyboard.hold()
    keyboard.hold(_KEY)
    assert keyboard.events == ["press", "escape", "release", "press"]


def test_a_key_already_held_at_the_start_is_ignored() -> None:
    keyboard = Keyboard(_KEY, _ESC)
    keyboard.hold(_KEY, _ESC)
    keyboard.hold()
    assert keyboard.events == []
    keyboard.hold(_KEY)
    assert keyboard.events == ["press"]


def test_no_other_key_is_ever_read() -> None:
    keyboard = Keyboard()
    keyboard.hold(0x41)
    assert keyboard.asked == {_KEY, _ESC}


def test_the_monitor_thread_starts_and_stops() -> None:
    keyboard = Keyboard()
    with keyboard.monitor:
        assert keyboard.monitor._thread.is_alive()
    assert not keyboard.monitor._thread.is_alive()


def test_key_codes() -> None:
    assert (PTT_KEYS["f1"], PTT_KEYS["f24"], PTT_KEYS["right ctrl"]) == (0x70, 0x87, 0xA3)


@pytest.mark.parametrize(("state", "down"), [(0x8000, True), (-32768, True), (1, False)])
def test_only_a_key_held_right_now_is_down(
    monkeypatch: pytest.MonkeyPatch, state: int, down: bool
) -> None:
    user32 = SimpleNamespace(GetAsyncKeyState=lambda key: state if key == _KEY else 0x8000)
    monkeypatch.setattr(hotkey, "ctypes", SimpleNamespace(windll=SimpleNamespace(user32=user32)))
    assert hotkey._is_down(_KEY) is down
