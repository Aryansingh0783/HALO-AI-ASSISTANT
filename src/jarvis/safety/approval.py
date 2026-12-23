"""User approval of a single action."""

import contextlib
import ctypes
import msvcrt
import sys
import time
from collections.abc import Callable
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from jarvis.safety.policy import RiskTier


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    tool: str
    description: str
    tier: RiskTier
    args_json: str


class ApprovalProvider(Protocol):
    def request(self, request: ApprovalRequest) -> bool: ...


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
        # A pasted "open notepad\ny" must not answer the prompt it triggers.
        self._discard_typeahead()
        return self._read_line("Run once? [y/N] ").strip().lower() in {"y", "yes"}
