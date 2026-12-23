"""User approval of a single action."""

import msvcrt
import sys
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


def _discard_typeahead() -> None:
    while msvcrt.kbhit():
        msvcrt.getwch()


class CliApprovalProvider:
    def __init__(
        self,
        read_line: Callable[[str], str] = input,
        is_interactive: Callable[[], bool] = lambda: sys.stdin.isatty(),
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
