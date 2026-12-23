"""User approval of a single action."""

import contextlib
import ctypes
import msvcrt
import sys
import time
from collections.abc import Callable
from threading import Event, Lock
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from jarvis.safety.policy import RiskTier

APPROVAL_TIMEOUT_S = 45.0


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    tool: str
    description: str
    tier: RiskTier
    args_json: str
    # What cannot be undone afterwards, or "" if nothing is lost.
    irreversible: str = ""


class ApprovalTimeout(Exception):
    """Nobody answered in time, which counts as a denial."""


class ApprovalProvider(Protocol):
    def request(self, request: ApprovalRequest) -> bool:
        """Return True to approve. Anything else denies, and so does any exception."""


def _is_console(descriptor: int) -> bool:
    mode = ctypes.c_uint32()
    handle = ctypes.c_void_p(msvcrt.get_osfhandle(descriptor))
    return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))


def _is_interactive() -> bool:
    # Windows also calls NUL a terminal, but nobody can answer there.
    return sys.stdin.isatty() and _is_console(sys.stdin.fileno())


def _drop_half_key() -> None:
    """Drop the second half of an arrow or function key, which `kbhit` does not report."""
    # Refused if a second half is waiting. Either way, the read below returns at once.
    with contextlib.suppress(OSError):
        msvcrt.ungetwch(" ")
    msvcrt.getwch()


def _discard_typeahead() -> None:
    while msvcrt.kbhit():
        msvcrt.getwch()
    _drop_half_key()


def cancellable_input(cancelled: Callable[[], bool]) -> Callable[[str], str]:
    """Return a stand-in for `input` that answers "" once `cancelled` is true."""

    def read(prompt: str) -> str:
        print(prompt, end="", flush=True)
        line = ""
        while not cancelled():
            if not msvcrt.kbhit():
                time.sleep(0.02)
                continue
            char = msvcrt.getwch()
            if char == "\x03":
                raise KeyboardInterrupt
            if char in "\r\n":
                print()
                # Checked again, as the request may have been cancelled during the key press.
                return "" if cancelled() else line
            if char in "\0\xe0":
                _drop_half_key()
            elif char == "\b":
                if line:
                    line = line[:-1]
                    print("\b \b", end="", flush=True)
            elif char.isprintable():
                line += char
                print(char, end="", flush=True)
        print("cancelled")
        return ""

    return read


class CliApprovalProvider:
    def __init__(
        self,
        read_line: Callable[[str], str] = input,
        is_interactive: Callable[[], bool] = _is_interactive,
        discard_typeahead: Callable[[], None] = _discard_typeahead,
    ) -> None:
        self._read_line = read_line
        self._is_interactive = is_interactive
        self._discard_typeahead = discard_typeahead

    def request(self, request: ApprovalRequest) -> bool:
        if not self._is_interactive():
            return False
        print(f"Approve {request.tool} (tier {request.tier.value})? {request.description}")
        print(f"  arguments: {request.args_json}")
        if request.irreversible:
            print(f"  warning: {request.irreversible}")
        # A pasted "open notepad\ny" must not answer the prompt it triggers.
        self._discard_typeahead()
        return self._read_line("Run once? [y/N] ").strip().lower() in {"y", "yes"}


class PendingApproval:
    """One question on the screen. The first answer counts, and none counts after the deadline."""

    def __init__(self, request: ApprovalRequest, seconds: float) -> None:
        self.request = request
        self._deadline = time.monotonic() + seconds
        self._lock = Lock()
        self._answered = Event()
        self._approved = False

    @property
    def seconds_left(self) -> float:
        return max(0.0, self._deadline - time.monotonic())

    def decide(self, approved: bool) -> None:
        with self._lock:
            if not self._answered.is_set():
                self._approved = approved is True and self.seconds_left > 0
                self._answered.set()

    def wait(self, seconds: float) -> bool:
        """Return whether it has been answered."""
        return self._answered.wait(seconds)

    @property
    def approved(self) -> bool:
        return self._answered.is_set() and self._approved


class CardApprovalProvider:
    """Asks through a card that `show` puts on the screen and `hide` removes.

    Runs on the worker thread, so an unresponsive screen ends in a timeout, never in a yes.
    """

    def __init__(
        self,
        show: Callable[[PendingApproval], None],
        hide: Callable[[PendingApproval], None],
        cancelled: Callable[[], bool],
        timeout: float = APPROVAL_TIMEOUT_S,
    ) -> None:
        self._show = show
        self._hide = hide
        self._cancelled = cancelled
        self._timeout = timeout

    def request(self, request: ApprovalRequest) -> bool:
        pending = PendingApproval(request, self._timeout)
        try:
            self._show(pending)
            while not pending.wait(0.02):
                if self._cancelled():
                    return False
                if not pending.seconds_left:
                    raise ApprovalTimeout
            return pending.approved and not self._cancelled()
        finally:
            # A click that is still on its way must not count.
            pending.decide(False)
            self._hide(pending)
