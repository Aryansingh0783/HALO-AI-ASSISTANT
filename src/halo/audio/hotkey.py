"""Global push-to-talk and Escape keys."""

import ctypes
import time
from collections.abc import Callable
from threading import Event, Thread
from typing import Self

_VK_ESCAPE = 0x1B
_POLL_S = 0.01

# Pause is missing because keyboards report it as released at once, even while it is held.
PTT_KEYS = {
    "right ctrl": 0xA3,
    "right shift": 0xA1,
    "right alt": 0xA5,
    "scroll lock": 0x91,
    **{f"f{number}": 0x6F + number for number in range(1, 25)},
}


def _is_down(key: int) -> bool:
    return bool(ctypes.windll.user32.GetAsyncKeyState(key) & 0x8000)


class HotkeyMonitor:
    """Polls two keys, so unlike a keyboard hook it never sees anything else that is typed.

    Windows hides key presses from it while a window running as administrator is in front.
    """

    def __init__(
        self,
        key: str,
        *,
        on_press: Callable[[float], None],
        on_release: Callable[[float], None],
        on_escape: Callable[[], None],
        is_down: Callable[[int], bool] = _is_down,
    ) -> None:
        self._key = PTT_KEYS[key]
        self._on_press = on_press
        self._on_release = on_release
        self._on_escape = on_escape
        self._is_down = is_down
        # A key that is already held when monitoring starts does not count as a press.
        self._talking = is_down(self._key)
        self._ignore_release = self._talking
        self._escaping = is_down(_VK_ESCAPE)
        self._stop = Event()
        self._thread = Thread(target=self._run, name="hotkeys", daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join(timeout=1)

    def _run(self) -> None:
        while not self._stop.wait(_POLL_S):
            self.poll()

    def poll(self) -> None:
        escaping = self._is_down(_VK_ESCAPE)
        if escaping and not self._escaping:
            self._on_escape()
        self._escaping = escaping

        talking = self._is_down(self._key)
        if talking and not self._talking:
            self._on_press(time.perf_counter())
        elif self._talking and not talking:
            if not self._ignore_release:
                self._on_release(time.perf_counter())
            self._ignore_release = False
        self._talking = talking
