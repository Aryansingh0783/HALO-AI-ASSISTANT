"""Risk tiers and the allow/ask/block decision."""

from collections.abc import Iterable, Mapping
from enum import IntEnum, StrEnum


class RiskTier(IntEnum):
    READ = 0
    LOW = 1
    SENSITIVE = 2
    FORBIDDEN = 3


class Decision(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    BLOCK = "block"


class Refusal(ValueError):
    """A check that a handler repeats has failed. The message is safe to show to the user."""


class PolicyConfigError(ValueError):
    """An override names an unknown tool or is looser than the tool's tier."""


_TIER_DEFAULT = {
    RiskTier.READ: Decision.ALLOW,
    RiskTier.LOW: Decision.ALLOW,
    RiskTier.SENSITIVE: Decision.ASK,
    RiskTier.FORBIDDEN: Decision.BLOCK,
}
_STRICTNESS = {Decision.ALLOW: 0, Decision.ASK: 1, Decision.BLOCK: 2}


class SafetyPolicy:
    def __init__(
        self,
        overrides: Mapping[str, Decision] | None = None,
        *,
        read_only: bool = False,
        full_control: bool = False,
    ) -> None:
        # Blocks everything that is not tier 0.
        self.read_only = read_only
        # The user's choice: what they ask for runs without approval, unless it is final.
        self.full_control = full_control
        # Coerced so that a plain string can never slip past an identity check.
        self._overrides = {name: Decision(value) for name, value in (overrides or {}).items()}

    def decide(
        self, tool: str, tier: RiskTier, *, tainted: bool = False, final: bool = False
    ) -> Decision:
        """`tainted` means that the model asks for it after it read text from outside, and `final`
        that it cannot be undone, which matters only with full control."""
        default = _TIER_DEFAULT[tier]
        if self.full_control and tier is not RiskTier.FORBIDDEN:
            default = Decision.ASK if final else Decision.ALLOW
        caution = Decision.ASK if tainted and tier is not RiskTier.READ else default
        mode = Decision.BLOCK if self.read_only and tier is not RiskTier.READ else default
        candidates = (default, caution, mode, self._overrides.get(tool, default))
        return max(candidates, key=_STRICTNESS.__getitem__)

    def check(self, tools: Iterable[tuple[str, RiskTier]]) -> None:
        tiers = dict(tools)
        for name, override in self._overrides.items():
            if name not in tiers:
                raise PolicyConfigError(f"Override for unknown tool: {name}")
            if _STRICTNESS[override] < _STRICTNESS[_TIER_DEFAULT[tiers[name]]]:
                raise PolicyConfigError(f"Override for {name} is looser than its risk tier")
